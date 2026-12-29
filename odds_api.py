"""Real player prop prices from The Odds API, on its free plan (500 credits a month).

What it costs: listing events is free; one event's player points odds from
one region costs 1 credit, and a reply with no data costs nothing. So the
plan here is one read per game per day, points only, US books, which comes to
about 250 credits in a busy month.

Quota guard (every run, before any paid call):
  * never spend the last QUOTA_FLOOR_SHARE (10%) of the monthly quota,
  * pace the rest over the days left in the month, and
  * never more than MAX_CREDITS_PER_DAY in one day.
The `x-requests-remaining` header from each reply keeps the guard honest.

Without ODDS_API_KEY nothing here runs and every prop keeps its estimated
price. Everything except fetch_* is pure, so it is tested offline.
"""
import calendar
import os

import nba_common as nc

API_BASE = "https://api.the-odds-api.com/v4/sports/basketball_nba"
MARKETS = {"player_points": "PTS"}       # rebounds/assists would triple the cost
REGIONS = "us"
MONTHLY_CREDITS = 500
QUOTA_FLOOR_SHARE = 0.10
MAX_CREDITS_PER_DAY = 16
TIMEOUT = 20
PREFERRED_BOOKS = ("draftkings", "fanduel", "betmgm", "williamhill_us", "espnbet")


def api_key():
    return (os.environ.get("ODDS_API_KEY") or "").strip() or None


def credits_allowed(remaining, used_today, today):
    """Credits this run may spend: 0 when the guard says stop.

    remaining: the quota left this month (None if unknown: treat the month as unused).
    used_today: credits already spent today (from the cache file).
    """
    if remaining is None:
        remaining = MONTHLY_CREDITS
    spendable = remaining - int(MONTHLY_CREDITS * QUOTA_FLOOR_SHARE)
    if spendable <= 0:
        return 0
    days_left = calendar.monthrange(today.year, today.month)[1] - today.day + 1
    daily = min(MAX_CREDITS_PER_DAY, max(1, spendable // days_left))
    return max(0, min(daily - used_today, spendable))


def team_abbr_by_name():
    """'Boston Celtics' -> 'BOS' (The Odds API uses full team names)."""
    from nba_api.stats.static import teams

    out = {t["full_name"]: t["abbreviation"] for t in teams.get_teams()}
    out["LA Clippers"] = "LAC"  # some books' spelling
    return out


def match_events(events, matchups, names=None):
    """{(away, home): event_id} for events in today's matchups (a set of (away, home))."""
    names = names or team_abbr_by_name()
    out = {}
    for e in events or []:
        home, away = names.get(e.get("home_team")), names.get(e.get("away_team"))
        if (away, home) in matchups and e.get("id"):
            out[(away, home)] = e["id"]
    return out


def parse_event_props(payload, books=PREFERRED_BOOKS):
    """Event odds reply -> {norm_name: {stat: {line, over, under, book}}}.

    Takes each player's line from the first book in `books` that has it (else
    any book), with that book's over and under prices (American odds).
    """
    by_book = {}
    for bm in payload.get("bookmakers") or []:
        key = bm.get("key")
        for m in bm.get("markets") or []:
            stat = MARKETS.get(m.get("key"))
            if not stat:
                continue
            for o in m.get("outcomes") or []:
                player, side = o.get("description"), str(o.get("name") or "").lower()
                if not player or side not in ("over", "under") or o.get("point") is None or o.get("price") is None:
                    continue
                slot = by_book.setdefault(key, {}).setdefault(nc.norm_name(player), {}).setdefault(
                    stat, {"line": float(o["point"]), "book": key})
                if float(o["point"]) == slot["line"]:
                    slot[side] = int(o["price"])
    order = [b for b in books if b in by_book] + [b for b in by_book if b not in books]
    out = {}
    for b in order:
        for player, stats in by_book[b].items():
            for stat, line in stats.items():
                if "over" in line and stat not in out.get(player, {}):
                    out.setdefault(player, {})[stat] = line
    return out


def attach_prices(projections, prices_by_matchup):
    """Put book_props on each projection row whose game and name have a price. Returns the count."""
    n = 0
    for row in projections or []:
        key = (row.get("matchup") or "").replace(" ", "")
        props = (prices_by_matchup.get(key) or {}).get(nc.norm_name(row.get("player", "")))
        if props:
            row["book_props"] = props
            n += 1
        else:
            row.pop("book_props", None)
    return n


# ------------------------------------------------------------------ network ---

def _get(path, params):
    import requests

    r = requests.get(f"{API_BASE}{path}", params={**params, "apiKey": api_key()}, timeout=TIMEOUT)
    r.raise_for_status()
    rem = r.headers.get("x-requests-remaining")
    last = r.headers.get("x-requests-last")
    return r.json(), (None if rem is None else int(float(rem))), (0 if last is None else int(float(last)))


def fetch_events():
    """Upcoming NBA events (free call): (events, remaining credits)."""
    data, remaining, _ = _get("/events", {})
    return data, remaining


def fetch_event_props(event_id):
    """(payload, remaining, cost) for one event's player points, US books."""
    return _get(f"/events/{event_id}/odds", {"regions": REGIONS, "markets": ",".join(MARKETS),
                                             "oddsFormat": "american"})

