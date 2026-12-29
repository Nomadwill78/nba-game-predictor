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


MIN_FIT_GAMES = 60  # walk-forward anchor fit waits for this many earlier games with a line
K_GRID = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 1.0)


def _winners(rows, key):
    """Games where `key`'s margin picked the winner (a pick'em line of 0 counts as a miss)."""
    return sum((r[key] > 0 and r["actual"] > 0) or (r[key] < 0 and r["actual"] < 0) for r in rows)


def anchor_study(rows, default_k=nc.MARKET_ANCHOR_K):
    """How the market-anchored pick (market + k x (model - market)) does on rows with both.

    rows: in date order, each with actual, model, market and date. k is refit
    walk-forward from earlier days only (the default k until MIN_FIT_GAMES
    games are in), so the result is out of sample. Also reports the average
    miss at fixed k values and the single best k in hindsight.
    """
    both = [r for r in rows if r["model"] is not None and r["market"] is not None]
    out = []
    for r in both:
        earlier = [(x["model"], x["market"], x["actual"]) for x in both if x["date"] < r["date"]]
        k = nc.fit_anchor_k(earlier) if len(earlier) >= MIN_FIT_GAMES else None
        k = default_k if k is None else k
        out.append({**r, "anchored": nc.anchor_margin(r["model"], r["market"], k), "k": k})
    by_k = {str(k): _mean([abs(r["actual"] - nc.anchor_margin(r["model"], r["market"], k)) for r in both])
            for k in K_GRID}
    return {
        "compared": len(both),
        "anchored_mae": _mean([abs(r["actual"] - r["anchored"]) for r in out]),
        "anchored_winners": _winners(out, "anchored"),
        "model_winners": _winners(both, "model"),
        "market_winners": _winners(both, "market"),
        "mae_by_k": by_k,
        "best_k_hindsight": nc.fit_anchor_k([(r["model"], r["market"], r["actual"]) for r in both]),
        "last_walk_forward_k": out[-1]["k"] if out else None,
    }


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
        rows.append({"actual": actual, "model": model, "market": g.get("market_margin"), "date": g["date"]})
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
        "anchor": anchor_study(rows),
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
        a = res["anchor"]
        print(f"Market-anchored pick (k refit walk-forward): average miss {a['anchored_mae']} points")
        print(f"Winners picked: anchored {a['anchored_winners']}, model {a['model_winners']}, "
              f"market {a['market_winners']} of {a['compared']}")
        print(f"Average miss by k: {a['mae_by_k']}")
        print(f"Best k in hindsight: {a['best_k_hindsight']}; latest walk-forward k: {a['last_walk_forward_k']} "
              f"(live setting: {nc.MARKET_ANCHOR_K})")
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
    # Anchoring: the market is right on average and the model is off by +/-4,
    # so the best share of the model's disagreement to keep is 0.
    rows = [{"date": f"2026-11-{1 + i // 4:02d}", "actual": 5.0, "market": 5.0, "model": 5.0 + (4 if i % 2 else -4)}
            for i in range(80)]
    a = anchor_study(rows)
    assert a["best_k_hindsight"] == 0.0 and a["compared"] == 80, a
    assert a["mae_by_k"]["0.0"] == 0.0 and a["mae_by_k"]["1.0"] == 4.0, a
    print("selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main(sys.argv))
