"""ESPN fallback for the data stats.nba.com usually supplies.

stats.nba.com does not answer requests from GitHub's servers (every call times
out), so the scheduled workflows never finish. ESPN's public scoreboard answers
from anywhere and is already used here for odds and injuries. This module turns
it into the slate, final scores, back-to-back flags and a team-strength number.

Team strength here is average point margin per game. NBA net rating is points
per 100 possessions, and teams average roughly 100 possessions a game, so the
two sit on about the same scale. It is an approximation, used only when
stats.nba.com is unreachable.

Parsers are pure (no network) so they can be unit tested offline.
"""
from datetime import date, datetime, timedelta

import nba_common as nc

SCOREBOARD_URL = f"{nc.ESPN_BASE}/scoreboard"
MAX_EVENTS = 1000
PRESEASON = 1  # ESPN season.type: 1 preseason, 2 regular season, 3 postseason

_cache = {}  # dates param -> parsed games, so one run asks ESPN once per range


def _to_int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def parse_scoreboard_games(scoreboard_json):
    """ESPN scoreboard payload -> list of game dicts.

    Each dict: event_id, date ('YYYY-MM-DD', the UTC date of tip-off, so a late
    US game can land on the next day; fetch_games() fixes this for single-day
    requests), home, away (nba_api-style abbreviations), home_score, away_score
    (int or None) and completed (bool).
    Malformed events are skipped.
    """
    games = []
    for ev in scoreboard_json.get("events", []):
        try:
            comp = ev["competitions"][0]
            sides = {c["homeAway"]: c for c in comp["competitors"]}
            home, away = sides["home"], sides["away"]
            status = (ev.get("status") or comp.get("status") or {}).get("type") or {}
            day = str(ev.get("date") or comp.get("date") or "")[:10]
            season_type = (ev.get("season") or {}).get("type")
            if season_type is not None and _to_int(season_type) == PRESEASON:
                continue  # preseason results say little about team strength
            games.append({
                "event_id": str(ev.get("id", "")),
                "date": day,
                "home": nc.norm_abbr(home["team"]["abbreviation"]),
                "away": nc.norm_abbr(away["team"]["abbreviation"]),
                "home_score": _to_int(home.get("score")),
                "away_score": _to_int(away.get("score")),
                "completed": bool(status.get("completed")),
                "started": status.get("state") in ("in", "post") or bool(status.get("completed")),
            })
        except (KeyError, IndexError, TypeError, AttributeError):
            continue
    return games


def started_matchups(games):
    """{(home, away)} for games that have tipped off (or finished)."""
    return {(g["home"], g["away"]) for g in games if g.get("started")}


def finals_by_matchup(games):
    """{(home, away): (home_pts, away_pts)} for completed games only."""
    out = {}
    for g in games:
        if g["completed"] and g["home_score"] is not None and g["away_score"] is not None:
            out[(g["home"], g["away"])] = (g["home_score"], g["away_score"])
    return out


def team_margins(games, last_n=None):
    """{abbr: average point margin} over completed games, newest last_n per team if given."""
    per_team = {}
    for g in sorted(games, key=lambda x: x["date"]):
        if not g["completed"] or g["home_score"] is None or g["away_score"] is None:
            continue
        diff = g["home_score"] - g["away_score"]
        per_team.setdefault(g["home"], []).append(diff)
        per_team.setdefault(g["away"], []).append(-diff)
    out = {}
    for abbr, diffs in per_team.items():
        if last_n:
            diffs = diffs[-last_n:]
        out[abbr] = round(sum(diffs) / len(diffs), 2)
    return out


def played_on(games, day):
    """Set of abbreviations with a game filed under `day` ('YYYY-MM-DD')."""
    out = set()
    for g in games:
        if g["date"] == day:
            out.update((g["home"], g["away"]))
    return out


def _date_param(day):
    return day.strftime("%Y%m%d") if isinstance(day, (date, datetime)) else str(day).replace("-", "")


def fetch_games(start, end=None):
    """Games from ESPN for one day or an inclusive date range. Raises on failure."""
    import requests

    dates = _date_param(start) if end is None else f"{_date_param(start)}-{_date_param(end)}"
    if dates in _cache:
        return [dict(g) for g in _cache[dates]]
    r = requests.get(SCOREBOARD_URL, params={"dates": dates, "limit": MAX_EVENTS}, timeout=nc.ESPN_TIMEOUT)
    r.raise_for_status()
    games = parse_scoreboard_games(r.json())
    if end is None:
        # A single-day request is filed under that day even when tip-off is after
        # midnight UTC, so trust the requested day over the timestamp.
        day = start.isoformat() if isinstance(start, (date, datetime)) else str(start)
        for g in games:
            g["date"] = day[:10]
    _cache[dates] = games
    return [dict(g) for g in games]


def season_start(today):
    """Roughly when the regular season starts for the season containing `today`."""
    year = today.year if today.month >= 9 else today.year - 1
    return date(year, 10, 1)


def fetch_season_games(today):
    """Completed-or-not games from season start to yesterday. Raises if ESPN is unreachable.

    Tries one date-range request first. If ESPN refuses ranges or returns
    nothing, asks one day at a time (cached, so recent form reuses it).
    """
    start, end = season_start(today), today - timedelta(days=1)
    if end < start:
        return []
    key = ("season", start, end)
    if key in _cache:
        return [dict(g) for g in _cache[key]]
    games = _fetch_season_games(start, end)
    _cache[key] = games
    return [dict(g) for g in games]


def _fetch_season_games(start, end):
    try:
        games = fetch_games(start, end)
        if games:
            return games
    except Exception as exc:  # noqa: BLE001
        nc.warn(f"ESPN refused a date-range request ({exc}); asking one day at a time.")
    games, errors, day = [], 0, start
    while day <= end:
        try:
            games.extend(fetch_games(day))
        except Exception:  # noqa: BLE001 - one bad day should not sink the season
            errors += 1
        day += timedelta(days=1)
    if errors and not games:
        raise RuntimeError(f"ESPN did not answer for any of {errors} days")
    return games


def fetch_season_margins(today, last_n=None):
    """{abbr: avg margin} for this season up to yesterday; {} on failure."""
    try:
        games = fetch_season_games(today)
    except Exception as exc:  # noqa: BLE001
        nc.warn(f"could not fetch season results from ESPN ({exc}).")
        return {}
    return team_margins(games, last_n=last_n)


def fetch_b2b_abbrs(today):
    """Abbreviations that played yesterday, or None if ESPN is unreachable."""
    yday = today - timedelta(days=1)
    try:
        return played_on(fetch_games(yday), yday.isoformat())
    except Exception as exc:  # noqa: BLE001
        nc.warn(f"could not fetch yesterday's games from ESPN ({exc}); assuming everyone is rested.")
        return None
