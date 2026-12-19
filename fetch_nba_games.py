import json
import math
import os
import sys
from datetime import datetime

try:
    import httpx
except ImportError:  # pragma: no cover - httpx is optional for local runs
    httpx = None

from nba_api.stats.endpoints import ScoreboardV2, LeagueDashTeamStats, PlayerGameLogs
from nba_api.stats.static import teams

import nba_common as nc

SEASON = "2026-27"
OUTPUT_FILE = "games_today.json"
MODEL_VERSION = "v2-rest-injury-form"

# Ratings = (1 - RECENT_BLEND) * season net rating + RECENT_BLEND * last-N-games net rating.
RECENT_GAMES = 15
RECENT_BLEND = 0.4

# Fallback model weights (used when Supabase is unconfigured/unreachable/empty).
DEFAULT_WEIGHTS = {
    "net_rating_weight": 0.65,
    "home_court_edge": 2.5,
    "rest_penalty": 1.5,
    "injury_scale": 0.15,
}
HOME_EDGE = DEFAULT_WEIGHTS["home_court_edge"]  # kept for backwards compatibility
MAX_INJURY_ADJ = 8.0  # cap on the injury adjustment, in points of margin

CUSTOM_HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nba.com/",
    "Connection": "keep-alive",
}

SUPABASE_TIMEOUT = 5.0  # seconds
MARGIN_STDEV = 12.0  # NBA single-game margin stdev, used for win probability


def warn(msg):
    print(f"WARNING: {msg}", file=sys.stderr)


def fail(msg):
    """Abort the run with a non-zero exit so the workflow shows red.

    OUTPUT_FILE is left untouched, so nothing stale gets re-committed as new.
    """
    print(f"ERROR: {msg}; {OUTPUT_FILE} left unchanged.", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------- Supabase ---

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
            f"{url}/rest/v1/nba_model_weights",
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
            f"{url}/rest/v1/nba_predictions",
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


# ------------------------------------------------------------------ Model ---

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


# ------------------------------------------------------------------ Fetch ---

def _missing(df, columns, label):
    """True (with a clear warning) if df lacks any of `columns`."""
    absent = [c for c in columns if c not in df.columns]
    if absent:
        warn(f"{label} is missing expected column(s) {absent}; available: {list(df.columns)}")
        return True
    return False


def _net_map(df):
    return {int(r["TEAM_ID"]): round(float(r["NET_RATING"]), 2) for _, r in df.iterrows()}


def build_todays_games():
    today = datetime.now()
    today_str = today.strftime("%Y-%m-%d")
    print(f"Fetching NBA slate and Net Ratings for {today_str}...")

    weights = load_model_weights()

    # Map team_id -> abbreviation using static teams list
    abbr_map = {t["id"]: t["abbreviation"] for t in teams.get_teams()}

    # Fetch team Net Ratings (season)
    try:
        team_stats = LeagueDashTeamStats(
            season=SEASON,
            measure_type_detailed_defense="Advanced",
            headers=CUSTOM_HEADERS,
            timeout=30,
        ).get_data_frames()[0]
    except Exception as exc:  # noqa: BLE001
        fail(f"could not fetch team net ratings ({exc})")

    if _missing(team_stats, ["TEAM_ID", "NET_RATING"], "LeagueDashTeamStats"):
        fail("LeagueDashTeamStats schema changed")

    # Prefer the API's own abbreviations when present, otherwise keep static map.
    if "TEAM_ABBREVIATION" in team_stats.columns:
        for _, row in team_stats.iterrows():
            abbr_map[int(row["TEAM_ID"])] = str(row["TEAM_ABBREVIATION"])
    else:
        warn("'TEAM_ABBREVIATION' not in LeagueDashTeamStats; using static team list.")

    season_net = _net_map(team_stats)

    # Recent form (last N games). Optional: fall back to season ratings.
    recent_net = {}
    try:
        recent_df = LeagueDashTeamStats(
            season=SEASON,
            measure_type_detailed_defense="Advanced",
            last_n_games=RECENT_GAMES,
            headers=CUSTOM_HEADERS,
            timeout=30,
        ).get_data_frames()[0]
        if not _missing(recent_df, ["TEAM_ID", "NET_RATING"], "LeagueDashTeamStats (recent)"):
            recent_net = _net_map(recent_df)
    except Exception as exc:  # noqa: BLE001
        warn(f"could not fetch last-{RECENT_GAMES}-game ratings ({exc}); using season ratings only.")
    net_map = {tid: blend_net(n, recent_net.get(tid)) for tid, n in season_net.items()}

    # Fetch today's games
    try:
        board = ScoreboardV2(game_date=today_str, headers=CUSTOM_HEADERS, timeout=30)
        games_df = board.get_data_frames()[0]
    except Exception as exc:  # noqa: BLE001
        fail(f"could not fetch today's slate ({exc})")

    if _missing(games_df, ["HOME_TEAM_ID", "VISITOR_TEAM_ID"], "ScoreboardV2 GameHeader"):
        fail("ScoreboardV2 schema changed")
    has_game_id = "GAME_ID" in games_df.columns
    if not has_game_id:
        warn("'GAME_ID' not in ScoreboardV2; using date_away_home as game_id.")

    # Optional context. Each degrades to "no adjustment" with a warning.
    b2b_ids = nc.fetch_b2b_team_ids(SEASON, today.date(), CUSTOM_HEADERS) or set()
    market = nc.fetch_market_margins(today_str)
    injuries = nc.fetch_injuries()
    values = {}
    if injuries:
        try:
            logs = PlayerGameLogs(
                season_nullable=SEASON, season_type_nullable="Regular Season",
                headers=CUSTOM_HEADERS, timeout=30,
            ).get_data_frames()[0]
            values = nc.player_values(logs)
        except Exception as exc:  # noqa: BLE001
            warn(f"could not fetch player logs for injury impact ({exc}); injuries ignored.")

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
        proj_margin, net_diff, rest_sign, inj_adj = project_margin(
            home_net, away_net, home_b2b, away_b2b, inj_diff, weights
        )
        market_margin = market.get((home_abbr, away_abbr))

        games_out.append({
            "away": away_abbr,
            "home": home_abbr,
            "away_net": away_net,
            "home_net": home_net,
            "away_b2b": away_b2b,
            "home_b2b": home_b2b,
            "inj_adj": inj_adj,
            "market_margin": market_margin,
            "proj_margin": proj_margin,
            "weights_used": dict(weights),
        })

        game_id = str(g["GAME_ID"]) if has_game_id else f"{today_str}_{away_abbr}_{home_abbr}"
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
            },
        })

    with open(OUTPUT_FILE, "w") as f:
        json.dump(games_out, f, indent=2)

    print(f"Saved {len(games_out)} games to {OUTPUT_FILE}.")

if __name__ == "__main__":
    build_todays_games()
