"""Benchmark: how far the market's spread misses, next to a replay of the model.

Phase 1 of the upgrade plan. For every finished game this season, compares
the actual home margin with:
  * the market: ESPN's closing spread for that game (DraftKings), and
  * the model: a walk-forward replay of the game formula with today's tuned
    weights, using each team's average point margin before that day in place
    of net rating (stats.nba.com is blocked on GitHub's servers).

Run on demand (it asks ESPN once per game day, so it takes a minute or two):
    python scripts/benchmark_market.py [--out market_benchmark.json]
The preview job runs it on every pull request and prints the result.
`--selftest` checks the math offline.
"""
import json
import os
import sys
from datetime import date, timedelta

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import espn_data  # noqa: E402
import nba_common as nc  # noqa: E402

WEIGHTS = {"net_rating_weight": 0.55, "home_court_edge": 1.8, "rest_penalty": 2.0}
MIN_GAMES = 5  # each team needs this many earlier games before the replay predicts


def _mean(xs):
    return round(sum(xs) / len(xs), 2) if xs else None


def replay_margin(game, earlier, weights=WEIGHTS):
    """Model's home margin for `game` from games before its date, or None if a team has too few."""
    per = {}
    for g in earlier:
        diff = g["home_score"] - g["away_score"]
        per.setdefault(g["home"], []).append(diff)
        per.setdefault(g["away"], []).append(-diff)
    h, a = per.get(game["home"], []), per.get(game["away"], [])
    if len(h) < MIN_GAMES or len(a) < MIN_GAMES:
        return None
    yday = (date.fromisoformat(game["date"]) - timedelta(days=1)).isoformat()
    played = {t for g in earlier if g["date"] == yday for t in (g["home"], g["away"])}
    rest_sign = int(game["away"] in played) - int(game["home"] in played)
    return (weights["net_rating_weight"] * (sum(h) / len(h) - sum(a) / len(a))
            + weights["home_court_edge"] + weights["rest_penalty"] * rest_sign)


def benchmark(games, weights=WEIGHTS):
    """games: finished games with home_score, away_score, date and market_margin (or None).

    Returns counts and average misses. model_mae and market_mae are on the
    same games (both a line and a replay), so they compare like for like.
    """
    done = sorted((g for g in games if g.get("completed") and g.get("home_score") is not None
                   and g.get("away_score") is not None), key=lambda g: g["date"])
    rows = []
    for g in done:
        earlier = [x for x in done if x["date"] < g["date"]]
        model = replay_margin(g, earlier, weights)
        actual = g["home_score"] - g["away_score"]
        rows.append({"actual": actual, "model": model, "market": g.get("market_margin")})
    both = [r for r in rows if r["model"] is not None and r["market"] is not None]
    return {
        "games": len(done),
        "games_with_line": sum(r["market"] is not None for r in rows),
        "compared": len(both),
        "model_mae": _mean([abs(r["actual"] - r["model"]) for r in both]),
        "market_mae": _mean([abs(r["actual"] - r["market"]) for r in both]),
        "model_closer_share": round(sum(abs(r["actual"] - r["model"]) < abs(r["actual"] - r["market"])
                                        for r in both) / len(both), 3) if both else None,
        "model_mae_all": _mean([abs(r["actual"] - r["model"]) for r in rows if r["model"] is not None]),
    }


def parse_pickcenter(summary_json, home, away):
    """ESPN game summary -> the pre-game spread as an expected home margin, or None."""
    for item in summary_json.get("pickcenter") or []:
        margin = nc.parse_spread_details(item.get("details"), home, away)
        if margin is not None:
            return margin
    return None


def _summary_line(game):
    import requests

    try:
        r = requests.get(f"{nc.ESPN_BASE}/summary", params={"event": game["event_id"]}, timeout=nc.ESPN_TIMEOUT)
        r.raise_for_status()
        return parse_pickcenter(r.json(), game["home"], game["away"])
    except Exception:  # noqa: BLE001
        return None


def fetch_season_with_lines(today):
    """Finished games this season with ESPN's spread attached (market_margin, None if ESPN has none).

    The scoreboard drops odds once a game is over, so missing lines are read
    from each game's summary page ("pickcenter"), a few requests at a time.
    """
    from concurrent.futures import ThreadPoolExecutor

    import requests

    games, day = [], espn_data.season_start(today)
    while day < today:
        try:
            r = requests.get(espn_data.SCOREBOARD_URL, params={"dates": day.strftime("%Y%m%d"),
                             "limit": espn_data.MAX_EVENTS}, timeout=nc.ESPN_TIMEOUT)
            r.raise_for_status()
            payload = r.json()
            lines = nc.parse_market_margins(payload)
            for g in espn_data.parse_scoreboard_games(payload):
                g["date"] = day.isoformat()
                g["market_margin"] = lines.get((g["home"], g["away"]))
                games.append(g)
        except Exception as exc:  # noqa: BLE001 - one bad day should not sink the season
            nc.warn(f"skipped {day} ({exc})")
        day += timedelta(days=1)
    missing = [g for g in games if g.get("completed") and g.get("market_margin") is None and g.get("event_id")]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for g, line in zip(missing, pool.map(_summary_line, missing)):
            g["market_margin"] = line
    return games


def main(argv):
    out = argv[argv.index("--out") + 1] if "--out" in argv else None
    today = nc.game_day().date()
    res = benchmark(fetch_season_with_lines(today))
    res["as_of"] = today.isoformat()
    print(f"Finished games: {res['games']}; with an ESPN line: {res['games_with_line']}; compared: {res['compared']}")
    if res["compared"]:
        print(f"Average miss, market spread: {res['market_mae']} points")
        print(f"Average miss, model replay:  {res['model_mae']} points (same games)")
        print(f"Model closer than the market in {res['model_closer_share']:.0%} of games")
    else:
        print("ESPN returned no lines for past games, so there is nothing to compare yet. "
              "The price log fills this in going forward.")
    if out:
        with open(out, "w") as f:
            json.dump(res, f, indent=2)
    return 0


def selftest():
    games = []
    d0 = date(2026, 11, 1)
    for i in range(12):  # AAA beats BBB by 10 at home every other day
        games.append({"date": (d0 + timedelta(days=2 * i)).isoformat(), "home": "AAA", "away": "BBB",
                      "home_score": 110, "away_score": 100, "completed": True, "market_margin": 8.0})
    res = benchmark(games)
    assert res["games"] == 12 and res["compared"] == 7, res  # first 5 dates have too few earlier games
    # Replay: 0.55 x (10 - -10) + 1.8 = 12.8, so it misses by 2.8; the market misses by 2.
    assert res["model_mae"] == 2.8 and res["market_mae"] == 2.0, res
    pc = {"pickcenter": [{"details": None}, {"provider": {"name": "ESPN BET"}, "details": "BBB -6.5"}]}
    assert parse_pickcenter(pc, "AAA", "BBB") == -6.5 and parse_pickcenter({}, "AAA", "BBB") is None
    print("selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main(sys.argv))
