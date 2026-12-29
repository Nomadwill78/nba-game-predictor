"""Benchmark: the new minutes projection (minutes.py) against the old one, on past games.

For every player game in the last TEST_DAYS days, rebuilds both minutes
projections from that player's earlier games only, then compares them with
the minutes he actually played, and the points each projection implies
(minutes x his points per minute over his last 10 games) with his real points.
Same players as the live props step: at least 5 earlier games and an 18-minute
average. Players who sat out are left out, as in grading.

The calibration multiplier is fit on the first half of the test days and
scored on the second half, so the "calibrated" row is out of sample.

Run on demand (reads ESPN box scores, a couple of minutes):
    python scripts/benchmark_minutes.py [--out minutes_benchmark.json]
The preview job runs it on every pull request. `--selftest` checks offline.
"""
import json
import os
import sys
from datetime import date, timedelta

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import minutes as mm  # noqa: E402
import nba_common as nc  # noqa: E402

HISTORY_DAYS = 40
TEST_DAYS = 14
MIN_GAMES = 5
MIN_AVG_MINUTES = 18.0


def _mean(xs):
    return round(sum(xs) / len(xs), 2) if xs else None


def replay(p_games, test_dates, calibration=1.0):
    """Dated per-game player rows -> one row per tested player game."""
    by_player, team_dates = {}, {}
    for r in p_games:
        by_player.setdefault(r["espn_id"] or r["player"], []).append(r)
        team_dates.setdefault(r["team"], set()).add(r["date"])
    out = []
    for games in by_player.values():
        games.sort(key=lambda g: g["date"], reverse=True)
        for i, r in enumerate(games):
            if r["date"] not in test_dates:
                continue
            hist = games[i + 1:]
            last10 = hist[:10]
            if len(hist) < MIN_GAMES or sum(g["min"] for g in last10) / len(last10) < MIN_AVG_MINUTES:
                continue
            ppm = sum(g["pts"] for g in last10) / sum(g["min"] for g in last10)
            before = {d for d in team_dates.get(r["team"], ()) if d < r["date"]}
            out.append({
                "date": r["date"], "min": r["min"], "pts": r["pts"], "ppm": ppm,
                "old": mm.old_minutes(hist),
                "new": mm.project_minutes(hist, before, calibration=1.0),
            })
    return out


def score(rows, key, calibration=1.0):
    mins = [r[key] * calibration for r in rows]
    return {
        "min_mae": _mean([abs(r["min"] - m) for r, m in zip(rows, mins)]),
        "min_bias": _mean([r["min"] - m for r, m in zip(rows, mins)]),
        "pts_mae": _mean([abs(r["pts"] - m * r["ppm"]) for r, m in zip(rows, mins)]),
        "pts_bias": _mean([r["pts"] - m * r["ppm"] for r, m in zip(rows, mins)]),
    }


def benchmark(rows):
    days = sorted({r["date"] for r in rows})
    half = set(days[: len(days) // 2])
    fit_rows = [r for r in rows if r["date"] in half]
    test_rows = [r for r in rows if r["date"] not in half]
    cal = mm.fit_calibration([(r["new"], r["min"]) for r in fit_rows]) or 1.0
    return {
        "player_games": len(rows), "days": len(days), "test_half_games": len(test_rows),
        "old_all": score(rows, "old"), "new_all": score(rows, "new"),
        "old_test_half": score(test_rows, "old"), "new_test_half": score(test_rows, "new"),
        "new_calibrated_test_half": score(test_rows, "new", cal),
        "calibration_fit_first_half": cal,
        "calibration_fit_all": mm.fit_calibration([(r["new"], r["min"]) for r in rows]),
    }


def fetch_player_games(today):
    import espn_data
    import espn_players

    games = {}
    for k in range(1, HISTORY_DAYS + 1):
        day = today - timedelta(days=k)
        try:
            for g in espn_data.fetch_games(day):
                if g.get("completed") and g.get("event_id"):
                    games[g["event_id"]] = g
        except Exception as exc:  # noqa: BLE001
            nc.warn(f"skipped {day} ({exc})")
    _, p_games, _ = espn_players._load_box_scores(games, espn_players.fetch_summary)
    return p_games


def main(argv):
    out = argv[argv.index("--out") + 1] if "--out" in argv else None
    today = nc.game_day().date()
    p_games = fetch_player_games(today)
    test_dates = {(today - timedelta(days=k)).isoformat() for k in range(1, TEST_DAYS + 1)}
    res = benchmark(replay(p_games, test_dates))
    res["as_of"] = today.isoformat()
    print(f"Player games tested: {res['player_games']} over {res['days']} days")
    for name in ("old_all", "new_all", "old_test_half", "new_test_half", "new_calibrated_test_half"):
        s = res[name]
        print(f"  {name:26s} minutes miss {s['min_mae']} (bias {s['min_bias']}), "
              f"points miss {s['pts_mae']} (bias {s['pts_bias']})")
    print(f"Calibration fit on the first half: {res['calibration_fit_first_half']}; on all: "
          f"{res['calibration_fit_all']} (live setting {mm.CALIBRATION})")
    if out:
        with open(out, "w") as f:
            json.dump(res, f, indent=2)
    return 0


def selftest():
    # One player: 30 minutes a game, 1 point a minute, with a 6-minute early exit 2 games ago.
    rows = []
    d0 = date(2026, 12, 1)
    for i in range(20):
        m = 6.0 if i == 17 else 30.0
        rows.append({"espn_id": "1", "player": "P", "team": "AAA", "date": (d0 + timedelta(days=i)).isoformat(),
                     "min": m, "pts": m, "reb": 0, "ast": 0})
    tested = replay(rows, {(d0 + timedelta(days=19)).isoformat()})
    assert len(tested) == 1, tested
    t = tested[0]
    assert t["new"] == 30.0 and t["old"] == 25.2, t  # the early exit drags the old average down
    s = score(tested, "new")
    assert s["min_mae"] == 0.0, s
    print("selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main(sys.argv))
