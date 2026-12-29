import json
import math
import os
import sys
import time
from datetime import datetime

try:
    import httpx
except ImportError:  # pragma: no cover - httpx is optional for local runs
    httpx = None

from nba_api.stats.endpoints import ScoreboardV2, LeagueDashTeamStats, PlayerGameLogs
from nba_api.stats.static import teams

import bet_tracker
import espn_data
import espn_players
import nba_common as nc

SEASON = "2026-27"
OUTPUT_FILE = "games_today.json"
MODEL_VERSION = "v4-market-anchored"

# Ratings = (1 - RECENT_BLEND) * season net rating + RECENT_BLEND * last-N-games net rating.
RECENT_GAMES = 15
RECENT_BLEND = 0.4

# Fallback model weights (used when Supabase is unconfigured/unreachable/empty).
DEFAULT_WEIGHTS = {
    "net_rating_weight": 0.55,
    "home_court_edge": 1.8,
    "rest_penalty": 2.0,
    "injury_scale": 0.15,
}
HOME_EDGE = DEFAULT_WEIGHTS["home_court_edge"]  # kept for backwards compatibility
MAX_INJURY_ADJ = 8.0  # cap on the injury adjustment, in points of margin

CUSTOM_HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
    "Connection": "keep-alive",
}

# stats.nba.com does not answer GitHub's servers at all, so keep the wait short
# and stop asking after the first call that fails every attempt (see below).
NBA_TIMEOUT = 20
NBA_MAX_RETRIES = 2
SUPABASE_TIMEOUT = 5.0  # seconds
MARGIN_STDEV = 14.0  # NBA single-game margin stdev, used for win probability


def warn(msg):
    print(f"WARNING: {msg}", file=sys.stderr)


def fail(msg):
    """Abort the run with a non-zero exit so the workflow shows red.

    OUTPUT_FILE is left untouched, so nothing stale gets re-committed as new.
    """
    print(f"ERROR: {msg}; {OUTPUT_FILE} left unchanged.", file=sys.stderr)
    sys.exit(1)


# ----------------------------------------------------------------- Supabase ---

def _supabase_config():
    if httpx is None:
        return None
    return nc.supabase_config()


def load_model_weights():
    """Return the latest weights from nba_model_weights, or DEFAULT_WEIGHTS.

    Never raises: missing env vars, an empty table, or any request failure
    falls back to defaults.
    """
    weights = dict(DEFAULT_WEIGHTS)
    cfg = _supabase_config()
    if cfg is None:
        print("Supabase not configured (or httpx missing); using default weights.")
        return weights
    url, key = cfg
    try:
        resp = httpx.get(
            f"{url.rstrip('/')}/rest/v1/nba_model_weights",
            params={"select": "*", "order": "effective_date.desc", "limit": "1"},
            headers=nc.sb_headers(key),
            timeout=SUPABASE_TIMEOUT,
        )
        resp.raise_for_status()
        rows = resp.json()
        if not rows:
            print("nba_model_weights is empty; using default weights.")
            return weights
        for name in DEFAULT_WEIGHTS:
            val = rows[0].get(name)
            if val is not None:
                weights[name] = float(val)
        print(f"Loaded model weights from Supabase (effective {rows[0].get('effective_date')}): {weights}")
    except Exception as exc:  # noqa: BLE001 - must never break the run
        warn(f"could not load model weights from Supabase ({exc}); using defaults.")
        weights = dict(DEFAULT_WEIGHTS)
    return weights


def log_prediction(row):
    """Upsert one projected game into nba_predictions. Never raises."""
    cfg = _supabase_config()
    if cfg is None:
        return False
    url, key = cfg
    try:
        resp = httpx.post(
            f"{url.rstrip('/')}/rest/v1/nba_predictions",
            params={"on_conflict": "game_id"},
            headers=nc.sb_headers(key, {"Prefer": "resolution=merge-duplicates,return=minimal"}),
            json=row,
            timeout=SUPABASE_TIMEOUT,
        )
        resp.raise_for_status()
        return True
    except Exception as exc:  # noqa: BLE001 - must never break the run
        warn(f"could not log prediction {row.get('game_id')} to Supabase ({exc}).")
        return False


# -------------------------------------------------------------------- Model ---

def project_margin(home_net, away_net, home_b2b, away_b2b, inj_diff, weights):
    """Projected home margin using the (possibly learned) weights.

    Rest-day modifier: a back-to-back team loses `rest_penalty` points.
    Injury modifier: `inj_diff` is (away_loss - home_loss), the injured
    players' combined value, so a hurt home team lowers the margin.
    `rest_sign` and `inj_diff` are stored so update_weights.py can tune them.
    """
    rest_sign = int(bool(away_b2b)) - int(bool(home_b2b))  # +1 favors home
    net_diff = home_net - away_net
    inj_adj = max(-MAX_INJURY_ADJ, min(MAX_INJURY_ADJ, weights["injury_scale"] * inj_diff))
    margin = (
        weights["net_rating_weight"] * net_diff
        + weights["home_court_edge"]
        + weights["rest_penalty"] * rest_sign
        + inj_adj
    )
    return round(margin, 1), net_diff, rest_sign, round(inj_adj, 2)


def home_win_prob(margin):
    return round(0.5 * (1.0 + math.erf(margin / (MARGIN_STDEV * math.sqrt(2)))), 4)


def blend_net(season_net, recent_net, blend=RECENT_BLEND):
    """Blend season and recent net ratings; fall back to season if recent is unknown."""
    if recent_net is None:
        return season_net
    return round((1 - blend) * season_net + blend * recent_net, 2)


# -------------------------------------------------------------------- Fetch ---

def _missing(df, columns, label):
    """True (with a clear warning) if df lacks any of `columns`."""
    absent = [c for c in columns if c not in df.columns]
    if absent:
        warn(f"{label} is missing expected column(s) {absent}; available: {list(df.columns)}")
        return True
    return False


def _net_map(df):
    return {int(r["TEAM_ID"]): round(float(r["NET_RATING"]), 2) for _, r in df.iterrows()}


_stats_down = False  # set once stats.nba.com has failed every attempt this run


def _retry_nba_call(fn, label, max_attempts=NBA_MAX_RETRIES):
    global _stats_down
    if _stats_down:
        raise RuntimeError("skipped: stats.nba.com did not answer earlier in this run")
    last_exc = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < max_attempts:
                delay = 2 ** attempt
                warn(f"{label} attempt {attempt}/{max_attempts} failed ({exc}); retrying in {delay}s...")
                time.sleep(delay)
    _stats_down = True
    raise last_exc


def _by_team_id(abbr_values, abbr_map):
    """{abbr: value} -> {team_id: value} using the static team list."""
    abbr_to_id = {abbr: tid for tid, abbr in abbr_map.items()}
    return {abbr_to_id[a]: v for a, v in abbr_values.items() if a in abbr_to_id}


STALE_LOG_DAYS = 4  # stats.nba.com player logs older than this are not used for injuries


def _newest_log_date(logs):
    import pandas as pd

    try:
        return pd.to_datetime(logs["GAME_DATE"]).max().date()
    except Exception:  # noqa: BLE001
        return None


def injury_values(injuries, slate_abbrs, today):
    """({team: {name: (value, avg_min)}}, source) for valuing injured players.

    Tries stats.nba.com player logs first (what injury_scale was tuned on),
    then ESPN box scores. source is "nba", "espn" or "off". "off" means every
    game's injury adjustment is 0 because injuries could not be counted, and
    is announced loudly instead of passing silently.
    """
    if not injuries:
        warn("INJURY ADJUSTMENT OFF: no injury report from ESPN, so every game's injury adjustment is 0.")
        return {}, "off"
    if not _stats_down:
        try:
            logs = _retry_nba_call(
                lambda: PlayerGameLogs(
                    season_nullable=SEASON,
                    season_type_nullable="Regular Season",
                    headers=CUSTOM_HEADERS,
                    timeout=NBA_TIMEOUT,
                ).get_data_frames()[0],
                "PlayerGameLogs",
            )
            newest = _newest_log_date(logs)
            if newest is None or (today.date() - newest).days > STALE_LOG_DAYS:
                warn(f"stats.nba.com player logs are stale (newest game {newest}); valuing injuries from ESPN.")
            else:
                values = nc.player_values(logs)
                if values:
                    return values, "nba"
        except Exception as exc:  # noqa: BLE001
            warn(f"could not fetch player logs from stats.nba.com ({exc}); valuing injuries from ESPN.")
    try:
        values = espn_players.fetch_injury_values(slate_abbrs, today.date())
        if values:
            return values, "espn"
        raise RuntimeError("no player values")
    except Exception as exc:  # noqa: BLE001
        warn(f"INJURY ADJUSTMENT OFF: could not value injured players from stats.nba.com or ESPN ({exc}); "
             "every game's injury adjustment is 0.")
        return {}, "off"


def injury_summary(away, home, injuries, values, inj_adj, top=3):
    """One log line per game: the adjustment and the injured players it counted."""
    def side(team):
        vals = values.get(team, {})
        hits = sorted((nc.status_weight(st) * vals[n][0], n, st)
                      for n, st in injuries.get(team, []) if n in vals)
        hits = [h for h in hits if h[0] > 0][::-1][:top]
        return ", ".join(f"{n} ({st}, {w:.1f})" for w, n, st in hits) or "none counted"
    return f"injuries {away} @ {home}: adj {inj_adj:+.2f} | {away}: {side(away)} | {home}: {side(home)}"


def _espn_slate(today, abbr_map):
    """Today's games from ESPN in ScoreboardV2's shape, or None on failure."""
    import pandas as pd

    abbr_to_id = {abbr: tid for tid, abbr in abbr_map.items()}
    try:
        games = espn_data.fetch_games(today.date())
    except Exception as exc:  # noqa: BLE001
        warn(f"could not fetch today's slate from ESPN either ({exc}).")
        return None
    rows = []
    for g in games:
        if g["home"] in abbr_to_id and g["away"] in abbr_to_id:
            rows.append({"HOME_TEAM_ID": abbr_to_id[g["home"]], "VISITOR_TEAM_ID": abbr_to_id[g["away"]]})
        else:
            warn(f"unknown ESPN team in {g['away']} @ {g['home']}; skipped.")
    return pd.DataFrame(rows, columns=["HOME_TEAM_ID", "VISITOR_TEAM_ID"])


def _load_cached_net_ratings(abbr_map):
    """Load cached team net ratings from existing OUTPUT_FILE if present, else empty dict."""
    abbr_to_id = {abbr: tid for tid, abbr in abbr_map.items()}
    cached = {}
    if os.path.exists(OUTPUT_FILE):
        try:
            with open(OUTPUT_FILE, "r") as f:
                prev = json.load(f)
            if isinstance(prev, list):
                for g in prev:
                    if not isinstance(g, dict):
                        continue
                    for side in ("away", "home"):
                        abbr = g.get(side)
                        net = g.get(f"{side}_net")
                        if abbr in abbr_to_id and net is not None:
                            cached[abbr_to_id[abbr]] = float(net)
        except Exception as exc:  # noqa: BLE001
            warn(f"could not read cached net ratings from {OUTPUT_FILE} ({exc}).")
    return cached


def keep_published(games, previous, started):
    """Swap in the already-published row for games that have tipped off.

    `started` is a set of (home, away), or None if unknown (keep every
    published row). Rows only match on the same date.
    """
    published = {(g.get("date"), g.get("home"), g.get("away")): g for g in previous if isinstance(g, dict)}
    return [
        published.get((g["date"], g["home"], g["away"]), g)
        if started is None or (g["home"], g["away"]) in started else g
        for g in games
    ]


def _load_published():
    try:
        with open(OUTPUT_FILE, encoding="utf-8-sig") as f:
            rows = json.load(f)
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def build_todays_games():
    today = nc.game_day()
    today_str = today.strftime("%Y-%m-%d")
    print(f"Fetching NBA slate and Net Ratings for {today_str}...")

    weights = load_model_weights()

    # Map team_id -> abbreviation using static teams list
    abbr_map = {t["id"]: t["abbreviation"] for t in teams.get_teams()}

    # Fetch team Net Ratings (season)
    season_net = {}
    try:
        team_stats = _retry_nba_call(
            lambda: LeagueDashTeamStats(
                season=SEASON,
                measure_type_detailed_defense="Advanced",
                headers=CUSTOM_HEADERS,
                timeout=NBA_TIMEOUT,
            ).get_data_frames()[0],
            "LeagueDashTeamStats",
        )
        if _missing(team_stats, ["TEAM_ID", "NET_RATING"], "LeagueDashTeamStats"):
            raise ValueError("LeagueDashTeamStats schema changed")

        # Prefer the API's own abbreviations when present, otherwise keep static map.
        if "TEAM_ABBREVIATION" in team_stats.columns:
            for _, row in team_stats.iterrows():
                abbr_map[int(row["TEAM_ID"])] = str(row["TEAM_ABBREVIATION"])
        else:
            warn("'TEAM_ABBREVIATION' not in LeagueDashTeamStats; using static team list.")

        season_net = _net_map(team_stats)
    except Exception as exc:  # noqa: BLE001
        warn(f"could not fetch team net ratings from stats.nba.com ({exc}); using ESPN point margins.")
        season_net = _by_team_id(espn_data.fetch_season_margins(today.date()), abbr_map)
        if not season_net:
            warn("no ESPN results either; falling back to cached ratings.")
            season_net = _load_cached_net_ratings(abbr_map)
        if not season_net:
            warn(f"no cached net ratings available in {OUTPUT_FILE}; using 0.0 default.")

    # Recent form (last N games). Optional: fall back to season ratings.
    recent_net = {}
    try:
        recent_df = _retry_nba_call(
            lambda: LeagueDashTeamStats(
                season=SEASON,
                measure_type_detailed_defense="Advanced",
                last_n_games=RECENT_GAMES,
                headers=CUSTOM_HEADERS,
                timeout=NBA_TIMEOUT,
            ).get_data_frames()[0],
            "LeagueDashTeamStats (recent)",
        )
        if not _missing(recent_df, ["TEAM_ID", "NET_RATING"], "LeagueDashTeamStats (recent)"):
            recent_net = _net_map(recent_df)
    except Exception as exc:  # noqa: BLE001
        warn(f"could not fetch last-{RECENT_GAMES}-game ratings from stats.nba.com ({exc}); trying ESPN.")
        recent_net = _by_team_id(espn_data.fetch_season_margins(today.date(), last_n=RECENT_GAMES), abbr_map)
        if not recent_net:
            warn("no recent ESPN results either; using season ratings only.")
    net_map = {tid: blend_net(n, recent_net.get(tid)) for tid, n in season_net.items()}

    # Fetch today's games
    try:
        board = _retry_nba_call(
            lambda: ScoreboardV2(game_date=today_str, headers=CUSTOM_HEADERS, timeout=NBA_TIMEOUT),
            "ScoreboardV2",
        )
        games_df = board.get_data_frames()[0]
    except Exception as exc:  # noqa: BLE001
        warn(f"could not fetch today's slate from stats.nba.com ({exc}); trying ESPN.")
        games_df = _espn_slate(today, abbr_map)
        if games_df is None:
            fail("could not fetch today's slate from stats.nba.com or ESPN")

    if _missing(games_df, ["HOME_TEAM_ID", "VISITOR_TEAM_ID"], "ScoreboardV2 GameHeader"):
        fail("ScoreboardV2 schema changed")

    # Optional context. Each degrades to "no adjustment" with a warning.
    if _stats_down:
        b2b_abbrs = espn_data.fetch_b2b_abbrs(today.date()) or set()
        b2b_ids = set(_by_team_id({a: True for a in b2b_abbrs}, abbr_map))
    else:
        b2b_ids = nc.fetch_b2b_team_ids(SEASON, today.date(), CUSTOM_HEADERS) or set()
    market, moneylines = nc.fetch_market_lines(today_str)
    injuries = nc.fetch_injuries()
    slate_abbrs = {abbr_map.get(int(g[c])) for _, g in games_df.iterrows()
                   for c in ("HOME_TEAM_ID", "VISITOR_TEAM_ID")} - {None}
    values, inj_source = injury_values(injuries, slate_abbrs, today)

    # Runs repeat through the day: never rewrite a saved pick once its game has started.
    try:
        started = espn_data.started_matchups(espn_data.fetch_games(today.date()))
    except Exception as exc:  # noqa: BLE001
        warn(f"could not check which games have started ({exc}); not saving predictions this run.")
        started = None

    games_out = []
    for _, g in games_df.iterrows():
        home_id = int(g["HOME_TEAM_ID"])
        away_id = int(g["VISITOR_TEAM_ID"])
        home_abbr = abbr_map.get(home_id, "HOME")
        away_abbr = abbr_map.get(away_id, "AWAY")

        home_net = net_map.get(home_id, 0.0)
        away_net = net_map.get(away_id, 0.0)
        home_b2b = home_id in b2b_ids
        away_b2b = away_id in b2b_ids
        inj_diff = nc.injury_loss(away_abbr, injuries, values) - nc.injury_loss(home_abbr, injuries, values)
        model_margin, net_diff, rest_sign, inj_adj = project_margin(
            home_net, away_net, home_b2b, away_b2b, inj_diff, weights
        )
        print(injury_summary(away_abbr, home_abbr, injuries, values, inj_adj))
        market_margin = market.get((home_abbr, away_abbr))
        home_ml, away_ml = moneylines.get((home_abbr, away_abbr), (None, None))
        # The pick starts from the book's line (spread, else no-vig moneyline)
        # and the model only nudges it. See nc.MARKET_ANCHOR_K.
        book_margin = bet_tracker.market_home_margin(
            {"market_margin": market_margin, "home_ml": home_ml, "away_ml": away_ml})
        proj_margin = nc.anchor_margin(model_margin, book_margin)
        anchor = "spread" if market_margin is not None else ("moneyline" if book_margin is not None else "none")

        games_out.append({
            "date": today_str,
            "away": away_abbr,
            "home": home_abbr,
            "away_net": away_net,
            "home_net": home_net,
            "away_b2b": away_b2b,
            "home_b2b": home_b2b,
            "inj_adj": inj_adj,
            "inj_source": inj_source,
            "market_margin": market_margin,
            "book_margin": None if book_margin is None else round(book_margin, 1),
            "home_ml": home_ml,
            "away_ml": away_ml,
            "model_margin": model_margin,
            "proj_margin": proj_margin,
            "anchor_k": nc.MARKET_ANCHOR_K,
            "anchored_to": anchor,
            "weights_used": dict(weights),
        })

        # Same key whichever source supplied the slate, so a rerun on the other
        # source updates this row instead of adding a duplicate prediction.
        game_id = f"{today_str}_{away_abbr}_{home_abbr}"
        if started is None or (home_abbr, away_abbr) in started:
            continue
        log_prediction({
            "game_date": today_str,
            "game_id": game_id,
            "home_team": home_abbr,
            "away_team": away_abbr,
            "predicted_margin": proj_margin,
            "predicted_home_win_prob": home_win_prob(proj_margin),
            "market_margin": market_margin,
            "model_version": MODEL_VERSION,
            # Weights plus the model inputs, so update_weights.py can tune them.
            "weights_used": {
                **weights,
                "net_diff": round(net_diff, 2),
                "rest_sign": rest_sign,
                "inj_diff": round(inj_diff, 2),
                # Where injured players were valued: "nba", "espn", or "off"
                # (no values, so inj_diff is 0 because injuries were not counted).
                "inj_source": inj_source,
                # The model's own margin before anchoring to the book: the tuner
                # fits the weights on this, not on the anchored pick.
                "model_margin": model_margin,
                "anchor_k": nc.MARKET_ANCHOR_K,
                "anchored_to": anchor,
            },
        })

    games_out = keep_published(games_out, _load_published(), started)

    with open(OUTPUT_FILE, "w") as f:
        json.dump(games_out, f, indent=2)

    print(f"Saved {len(games_out)} games to {OUTPUT_FILE}.")


if __name__ == "__main__":
    build_todays_games()
