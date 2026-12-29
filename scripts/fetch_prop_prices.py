"""Attach real player points prices (The Odds API, free plan) to today's projections.

Runs after fetch_player_props.py. Reads games_today.json and
player_projections.json, reads each unstarted game's player points odds at
most once a day (cached in prop_prices.json, which the workflow commits), and
writes them onto the projection rows as book_props:
    {"PTS": {"line": 22.5, "over": -115, "under": -105, "book": "draftkings"}}
picks.js then prices those legs for real, so the value rule can check them.

The quota guard in odds_api.credits_allowed decides how many paid calls this
run may make. With no ODDS_API_KEY secret it does nothing, and every prop
keeps its estimated price. It never fails the pipeline.
"""
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import espn_data  # noqa: E402
import nba_common as nc  # noqa: E402
import odds_api  # noqa: E402

GAMES_FILE = os.path.join(ROOT, "games_today.json")
PROPS_FILE = os.path.join(ROOT, "player_projections.json")
CACHE_FILE = os.path.join(ROOT, "prop_prices.json")


def _load(path, default):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def save_lines(slate_date, projections, games):
    """Save the book's points line on nba_prop_predictions rows for newly priced games,
    so grading can compare the model with real lines. Best effort."""
    cfg = nc.supabase_config()
    if cfg is None or not games:
        return
    saved = 0
    for row in projections or []:
        line = (row.get("book_props") or {}).get("PTS")
        if not line or (row.get("matchup") or "").replace(" ", "") not in games or row.get("player_id") is None:
            continue
        try:
            nc.sb_patch(cfg, "nba_prop_predictions",
                        {"game_date": slate_date, "player_id": row["player_id"], "stat": "PTS"},
                        {"book_line": line["line"], "book_over": line.get("over"),
                         "book_under": line.get("under"), "book": line.get("book")})
            saved += 1
        except Exception as exc:  # noqa: BLE001
            nc.warn(f"could not save book lines to the database ({exc}); run the v5 lines of supabase/schema.sql.")
            return
    print(f"Saved {saved} book line(s) to nba_prop_predictions.")


def main():
    if not odds_api.api_key():
        print("ODDS_API_KEY not set; player props keep estimated prices.")
        return 0
    games = _load(GAMES_FILE, [])
    proj = _load(PROPS_FILE, {})
    if not isinstance(games, list) or not games or not isinstance(proj, dict):
        print("No games or projections today; no prop prices fetched.")
        return 0
    slate_date = str(games[0].get("date"))
    today = datetime.strptime(slate_date, "%Y-%m-%d").date()
    cache = _load(CACHE_FILE, {})
    if cache.get("date") != slate_date:
        cache = {"date": slate_date, "credits_used": 0, "remaining": cache.get("remaining"), "games": {}}

    matchups = {(g["away"], g["home"]) for g in games}
    try:
        started = espn_data.started_matchups(espn_data.fetch_games(today))
    except Exception as exc:  # noqa: BLE001
        nc.warn(f"could not check which games have started ({exc}); checking every game.")
        started = set()
    todo = [(a, h) for a, h in sorted(matchups)
            if (h, a) not in started and not cache["games"].get(f"{a}@{h}")]

    newly = []
    if todo:
        try:
            events, remaining = odds_api.fetch_events()  # free
            if remaining is not None:
                cache["remaining"] = remaining
            ids = odds_api.match_events(events, set(todo))
        except Exception as exc:  # noqa: BLE001
            nc.warn(f"could not list events from The Odds API ({exc}); props keep estimated prices.")
            ids = {}
        for away, home in todo:
            if (away, home) not in ids:
                continue
            allowed = odds_api.credits_allowed(cache.get("remaining"), cache["credits_used"], today)
            if allowed <= 0:
                print(f"Prop price quota guard: no more paid reads today "
                      f"({cache['credits_used']} used today, {cache.get('remaining')} left this month).")
                break
            try:
                payload, remaining, cost = odds_api.fetch_event_props(ids[(away, home)])
            except Exception as exc:  # noqa: BLE001
                nc.warn(f"could not read prop prices for {away} @ {home} ({exc}).")
                continue
            cache["credits_used"] += cost
            if remaining is not None:
                cache["remaining"] = remaining
            players = odds_api.parse_event_props(payload)
            if players:  # nothing posted yet: try again next run (an empty reply is free)
                newly.append(f"{away}@{home}")
                cache["games"][f"{away}@{home}"] = {
                    "event_id": ids[(away, home)], "players": players,
                    "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        _save(CACHE_FILE, cache)

    prices = {k: v.get("players") or {} for k, v in cache["games"].items()}
    n = odds_api.attach_prices(proj.get("projections"), prices)
    _save(PROPS_FILE, proj)
    save_lines(slate_date, proj.get("projections"), set(newly))
    print(f"Prop prices: {len(prices)} game(s) priced, {n} player(s) with a real points line; "
          f"{cache['credits_used']} credit(s) used today, {cache.get('remaining')} left this month.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - extra step: never stop the pipeline
        nc.warn(f"prop prices step failed ({exc}); props keep estimated prices.")
        sys.exit(0)
