"""Shared helpers: ESPN odds + injuries, schedule rest flags, Supabase REST.

Everything here is best-effort and returns an empty result (with a warning)
instead of raising, except where noted. Callers decide how loud to be.
"""
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
ESPN_TIMEOUT = 20

# ESPN abbreviations that differ from nba_api's.
ESPN_ABBR = {"GS": "GSW", "NY": "NYK", "SA": "SAS", "NO": "NOP", "UTAH": "UTA", "WSH": "WAS", "PHO": "PHX"}

# How likely each ESPN injury status is to mean "does not play".
STATUS_WEIGHT = {
    "out": 1.0,
    "doubtful": 0.75,
    "questionable": 0.4,
    "day-to-day": 0.3,
    "probable": 0.1,
}

MIN_VALUE_MINUTES = 15.0  # ignore deep-bench players when valuing injuries


def warn(msg):
    print(f"WARNING: {msg}", file=sys.stderr)


def game_day(now=None):
    """Current time in US Eastern, whose calendar date is the NBA's game date."""
    eastern = ZoneInfo("America/New_York")
    return now.astimezone(eastern) if now else datetime.now(eastern)


def norm_abbr(abbr):
    abbr = str(abbr).upper()
    return ESPN_ABBR.get(abbr, abbr)


def norm_name(name):
    """'Dennis Schröder Jr.' -> 'dennis schroder' (for cross-source matching)."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z\s]", "", s.lower())
    parts = [p for p in s.split() if p not in {"jr", "sr", "ii", "iii", "iv", "v"}]
    return " ".join(parts)


def status_weight(status):
    s = str(status or "").lower()
    if "out" in s:  # "Out", "Out For Season"
        return 1.0
    for key, w in STATUS_WEIGHT.items():
        if key in s:
            return w
    return 0.0


# --------------------------------------------------------------- market ---

def parse_spread_details(details, home, away):
    """ESPN odds 'details' ('POR -4.5', 'EVEN') -> expected HOME margin or None."""
    if not details:
        return None
    d = str(details).strip().upper()
    if d in ("EVEN", "PK", "PICK", "PICKEM", "PICK'EM"):
        return 0.0
    m = re.match(r"^([A-Z]+)\s*([+-]?\d+(?:\.\d+)?)$", d)
    if not m:
        return None
    fav, pts = norm_abbr(m.group(1)), abs(float(m.group(2)))
    if fav == home:
        return pts
    if fav == away:
        return -pts
    return None


def parse_market_margins(scoreboard_json):
    """Pure parser: ESPN scoreboard payload -> {(home, away): expected_home_margin}."""
    out = {}
    for ev in scoreboard_json.get("events", []):
        try:
            comp = ev["competitions"][0]
            teams = {c["homeAway"]: norm_abbr(c["team"]["abbreviation"]) for c in comp["competitors"]}
            odds = comp.get("odds") or []
            margin = parse_spread_details(odds[0].get("details"), teams["home"], teams["away"]) if odds else None
            if margin is not None:
                out[(teams["home"], teams["away"])] = margin
        except (KeyError, IndexError, TypeError):
            continue
    return out


def parse_american(value):
    """American odds from ESPN ('-150', '+130', 130, 'EVEN') -> int, or None."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().upper()
    if text in ("EVEN", "EV", "PK"):
        return 100
    try:
        num = int(round(float(text.replace("+", ""))))
    except ValueError:
        return None
    return num if abs(num) >= 100 else None


def _side_moneyline(odds_item, side):
    """One side's moneyline from an ESPN odds item, in either of ESPN's layouts."""
    team_odds = odds_item.get(f"{side}TeamOdds") or {}
    ml = parse_american(team_odds.get("moneyLine"))
    if ml is not None:
        return ml
    block = ((odds_item.get("moneyline") or {}).get(side)) or {}
    for when in ("close", "current", "open"):
        ml = parse_american((block.get(when) or {}).get("odds"))
        if ml is not None:
            return ml
    return None


def parse_moneylines(scoreboard_json):
    """Pure parser: ESPN scoreboard payload -> {(home, away): (home_ml, away_ml)}.

    Either price may be None when ESPN lists only one side. Games with no
    moneyline at all are left out.
    """
    out = {}
    for ev in scoreboard_json.get("events", []):
        try:
            comp = ev["competitions"][0]
            teams = {c["homeAway"]: norm_abbr(c["team"]["abbreviation"]) for c in comp["competitors"]}
            odds = comp.get("odds") or []
            if not odds:
                continue
            home_ml, away_ml = _side_moneyline(odds[0], "home"), _side_moneyline(odds[0], "away")
            if home_ml is not None or away_ml is not None:
                out[(teams["home"], teams["away"])] = (home_ml, away_ml)
        except (KeyError, IndexError, TypeError, AttributeError):
            continue
    return out


def fetch_market_lines(date_str):
    """(spreads, moneylines) from one ESPN scoreboard request; ({}, {}) on failure."""
    import requests

    try:
        r = requests.get(f"{ESPN_BASE}/scoreboard", params={"dates": date_str.replace("-", "")}, timeout=ESPN_TIMEOUT)
        r.raise_for_status()
        payload = r.json()
        return parse_market_margins(payload), parse_moneylines(payload)
    except Exception as exc:  # noqa: BLE001
        warn(f"could not fetch market odds from ESPN ({exc}); continuing without them.")
        return {}, {}


def fetch_market_margins(date_str):
    """{(home, away): expected home margin} from ESPN/DraftKings; {} on failure."""
    import requests

    try:
        r = requests.get(f"{ESPN_BASE}/scoreboard", params={"dates": date_str.replace("-", "")}, timeout=ESPN_TIMEOUT)
        r.raise_for_status()
        return parse_market_margins(r.json())
    except Exception as exc:  # noqa: BLE001
        warn(f"could not fetch market spreads from ESPN ({exc}); continuing without them.")
        return {}


# ------------------------------------------------------------- injuries ---

def parse_injuries(injuries_json, nickname_to_abbr):
    """Pure parser -> {team_abbr: [(normalized_name, status)]}."""
    out = {}
    for team in injuries_json.get("injuries", []):
        display = str(team.get("displayName", "")).lower()
        abbr = next((a for nick, a in nickname_to_abbr.items() if nick in display), None)
        if not abbr:
            continue
        for item in team.get("injuries", []):
            name = (item.get("athlete") or {}).get("displayName")
            if name:
                out.setdefault(abbr, []).append((norm_name(name), item.get("status", "")))
    return out


def fetch_injuries():
    """{team_abbr: [(normalized_name, status)]} from ESPN; {} on failure."""
    import requests
    from nba_api.stats.static import teams

    try:
        r = requests.get(f"{ESPN_BASE}/injuries", timeout=ESPN_TIMEOUT)
        r.raise_for_status()
        nick = {t["nickname"].lower(): t["abbreviation"] for t in teams.get_teams()}
        return parse_injuries(r.json(), nick)
    except Exception as exc:  # noqa: BLE001
        warn(f"could not fetch injuries from ESPN ({exc}); continuing without them.")
        return {}


def player_values(logs_df, n=10):
    """{team_abbr: {norm_name: (value, avg_min)}} from recent player game logs.

    value = per-game PTS + 0.7*AST + 0.5*REB over the last n games: a crude
    one-number proxy for how much a player contributes.
    """
    need = {"PLAYER_NAME", "TEAM_ABBREVIATION", "GAME_DATE", "MIN", "PTS", "REB", "AST"}
    if logs_df is None or logs_df.empty or not need <= set(logs_df.columns):
        warn("player logs missing/changed; injury impact disabled.")
        return {}
    df = logs_df.sort_values("GAME_DATE", ascending=False)
    out = {}
    for name, g in df.groupby("PLAYER_NAME"):
        g = g.head(n)
        avg_min = float(g["MIN"].mean())
        if avg_min < MIN_VALUE_MINUTES:
            continue
        value = float((g["PTS"] + 0.7 * g["AST"] + 0.5 * g["REB"]).mean())
        out.setdefault(str(g["TEAM_ABBREVIATION"].iloc[0]), {})[norm_name(name)] = (value, avg_min)
    return out


def injury_loss(team_abbr, injuries, values):
    """Probability-weighted sum of the injured players' values for one team."""
    team_vals = values.get(team_abbr, {})
    total = 0.0
    for name, status in injuries.get(team_abbr, []):
        if name in team_vals:
            total += status_weight(status) * team_vals[name][0]
    return total


# ----------------------------------------------------------------- rest ---

def b2b_team_ids(log_df, today):
    """Pure: team ids that played yesterday, from a team game-log frame."""
    if log_df is None or not {"TEAM_ID", "GAME_DATE"} <= set(log_df.columns):
        return None
    yday = (today - timedelta(days=1)).isoformat()
    played = log_df[log_df["GAME_DATE"].astype(str).str[:10] == yday]
    return {int(t) for t in played["TEAM_ID"]}


def fetch_b2b_team_ids(season, today, headers):
    """Set of team ids playing on the second night of a back-to-back.

    Returns None (callers treat as 'unknown, assume rested') on failure.
    """
    from nba_api.stats.endpoints import LeagueGameLog

    yday = today - timedelta(days=1)
    stamp = yday.strftime("%m/%d/%Y")
    try:
        df = LeagueGameLog(
            season=season,
            player_or_team_abbreviation="T",
            season_type_all_star="Regular Season",
            date_from_nullable=stamp,
            date_to_nullable=stamp,
            headers=headers,
            timeout=30,
        ).get_data_frames()[0]
    except Exception as exc:  # noqa: BLE001
        warn(f"could not fetch schedule for back-to-back flags ({exc}); assuming everyone is rested.")
        return None
    ids = b2b_team_ids(df if len(df.columns) else None, today)
    if ids is None:
        if df.empty:
            return set()  # nobody played yesterday: valid empty answer
        warn("team game log columns changed; assuming everyone is rested.")
    return ids


# ------------------------------------------------------------- supabase ---

def clean_supabase_url(url):
    """Project URL only: the dashboard also shows it with /rest/v1/ on the end."""
    url = (url or "").strip().rstrip("/")
    return url[: -len("/rest/v1")] if url.endswith("/rest/v1") else url


def supabase_config():
    url = clean_supabase_url(os.environ.get("SUPABASE_URL"))
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    return (url, key) if url and key else None


def sb_headers(key, extra=None):
    h = {"apikey": key, "Content-Type": "application/json"}
    if not key.startswith("sb_"):  # new sb_secret_ keys are not JWTs: apikey only
        h["Authorization"] = f"Bearer {key}"
    if extra:
        h.update(extra)
    return h


def sb_get(cfg, table, timeout=15.0, **params):
    import httpx

    url, key = cfg
    r = httpx.get(f"{url}/rest/v1/{table}", params=params, headers=sb_headers(key), timeout=timeout)
    r.raise_for_status()
    return r.json()


def sb_get_all(cfg, table, **params):
    """Page through a PostgREST table (default cap is 1000 rows per request)."""
    rows, offset = [], 0
    while True:
        page = sb_get(cfg, table, limit="1000", offset=str(offset), **params)
        rows += page
        if len(page) < 1000:
            return rows
        offset += 1000


def sb_upsert(cfg, table, rows, on_conflict, chunk=500, timeout=30.0):
    """Bulk upsert (merge-duplicates). Raises on HTTP errors."""
    import httpx

    url, key = cfg
    for i in range(0, len(rows), chunk):
        r = httpx.post(
            f"{url}/rest/v1/{table}",
            params={"on_conflict": on_conflict},
            headers=sb_headers(key, {"Prefer": "resolution=merge-duplicates,return=minimal"}),
            json=rows[i:i + chunk],
            timeout=timeout,
        )
        r.raise_for_status()


def sb_patch(cfg, table, match, payload, timeout=15.0):
    """Update rows matching {column: value} (equality). Raises on HTTP errors."""
    import httpx

    url, key = cfg
    r = httpx.patch(
        f"{url}/rest/v1/{table}",
        params={k: f"eq.{v}" for k, v in match.items()},
        headers=sb_headers(key, {"Prefer": "return=minimal"}),
        json=payload,
        timeout=timeout,
    )
    r.raise_for_status()


# ------------------------------------------------------- market anchoring ---
# Game picks start from the book's line and the model only nudges it:
#     pick margin = market + MARKET_ANCHOR_K * (model margin - market)
# The market's spread misses by less than the model on its own (11.03 vs 11.19
# pts over 379 games this season; 10.8 vs 11.4 on the first 29 graded picks),
# so the model keeps only a small share of its disagreement with the book.
# K is fit by scripts/benchmark_market.py (walk-forward, least squares); 0 means
# "copy the book", 1 means "ignore the book". With no line, the model stands alone.
MARKET_ANCHOR_K = 0.2
ANCHOR_K_BOUNDS = (0.0, 0.5)


def anchor_margin(model_margin, market_margin, k=MARKET_ANCHOR_K):
    """Home margin for the pick: the market's line nudged toward the model by share k."""
    if model_margin is None:
        return None if market_margin is None else round(float(market_margin), 1)
    if market_margin is None:
        return round(float(model_margin), 1)
    m = float(market_margin)
    return round(m + k * (float(model_margin) - m), 1)


def fit_anchor_k(rows, bounds=ANCHOR_K_BOUNDS):
    """Least-squares share of the model's disagreement with the book that is worth keeping.

    rows: (model, market, actual) home margins. Solves
        actual - market = k * (model - market)
    and clips k to `bounds`. None if there is nothing to fit on.
    """
    pts = [(float(x) - float(m), float(a) - float(m)) for x, m, a in rows
           if x is not None and m is not None and a is not None]
    den = sum(d * d for d, _ in pts)
    if den <= 1e-9:
        return None
    k = sum(d * y for d, y in pts) / den
    return round(max(bounds[0], min(bounds[1], k)), 3)
