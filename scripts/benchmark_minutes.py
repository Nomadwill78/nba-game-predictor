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
    for games in by_player.values():
        games.sort(key=lambda g: g["date"], reverse=True)

    def regular(games, day, team):
        """(projected minutes, played that day?) for a rotation player as of `day`, else None.

        Rotation = averages MIN_AVG_MINUTES over his last 10 games before `day`
        and played in one of the team's last 3 games, as the live props step sees it."""
        hist = [g for g in games if g["date"] < day]
        last10 = hist[:10]
        if len(hist) < MIN_GAMES or sum(g["min"] for g in last10) / len(last10) < MIN_AVG_MINUTES:
            return None
        recent = sorted((d for d in team_dates.get(team, ()) if d < day), reverse=True)[:3]
        if hist[0]["team"] != team or hist[0]["date"] not in recent:
            return None
        before = {d for d in team_dates.get(team, ()) if d < day}
        return mm.project_minutes(hist, before, calibration=1.0, current_team=team), any(g["date"] == day for g in games)

    # Minutes freed by rotation players who sat out each team-game (they have no row that day).
    freed = {}
    for day in test_dates:
        for team, dates in team_dates.items():
            if day not in dates:
                continue
            out_min = rest_min = 0.0
            for games in by_player.values():
                if not any(g["team"] == team for g in games):
                    continue
                reg = regular(games, day, team)
                if reg is None or reg[0] is None:
                    continue
                if reg[1]:
                    rest_min += reg[0]
                else:
                    out_min += reg[0]
            freed[(day, team)] = out_min / rest_min if rest_min else 0.0

    out = []
    for games in by_player.values():
        for i, r in enumerate(games):
            if r["date"] not in test_dates:
                continue
            hist = games[i + 1:]
            last10 = hist[:10]
            if len(hist) < MIN_GAMES or sum(g["min"] for g in last10) / len(last10) < MIN_AVG_MINUTES:
                continue
            ppm = sum(g["pts"] for g in last10) / sum(g["min"] for g in last10)
            before = {d for d in team_dates.get(r["team"], ()) if d < r["date"]}
            new = mm.project_minutes(hist, before, calibration=1.0, current_team=r["team"])
            out.append({
                "date": r["date"], "min": r["min"], "pts": r["pts"], "ppm": ppm,
                "old": mm.old_minutes(hist), "new": new,
                # Extra minutes per unit of redistribution share: the live step's
                # injury boost is share x this (capped), when teammates sit out.
                "boost_unit": (new or 0.0) * freed.get((r["date"], r["team"]), 0.0),
            })
    return out


def boost_study(rows, live_share=0.7, cap=4.0):
    """How much of a sitting teammate's minutes the remaining rotation players really get.

    Fits share s in actual - projected = s x boost_unit on team-games where a
    rotation player sat, and scores the live share against it."""
    hit = [r for r in rows if r["boost_unit"] > 0 and r["new"]]
    den = sum(r["boost_unit"] ** 2 for r in hit)
    s = sum(r["boost_unit"] * (r["min"] - r["new"]) for r in hit) / den if den else None

    def mae(share):
        return _mean([abs(r["min"] - r["new"] - min(cap, share * r["boost_unit"])) for r in hit])
    return {"games_with_absences": len(hit), "fitted_share": None if s is None else round(s, 3),
            "mae_no_boost": mae(0.0), "mae_live_share": mae(live_share),
            "mae_fitted_share": None if s is None else mae(max(0.0, s)),
            "avg_live_boost": _mean([min(cap, live_share * r["boost_unit"]) for r in hit])}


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
        "injury_boost": boost_study(rows),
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
    b = res["injury_boost"]
    print(f"Injury minutes boost, {b['games_with_absences']} player games with a rotation teammate out: "
          f"minutes miss {b['mae_no_boost']} with no boost, {b['mae_live_share']} at the live share "
          f"(avg +{b['avg_live_boost']} min), {b['mae_fitted_share']} at the fitted share {b['fitted_share']}")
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
    # A teammate (20 min a game) sits out the last day and P plays 36 instead of 30:
    # boost_unit = 30 x 20/30 = 20, so the fitted share is 6/20 = 0.3.
    mate = [{"espn_id": "2", "player": "Q", "team": "AAA", "date": (d0 + timedelta(days=i)).isoformat(),
             "min": 20.0, "pts": 10, "reb": 0, "ast": 0} for i in range(19)]
    rows[-1] = {**rows[-1], "min": 36.0, "pts": 36.0}
    tested = replay(rows + mate, {(d0 + timedelta(days=19)).isoformat()})
    assert [t["boost_unit"] for t in tested] == [20.0], tested
    b = boost_study(tested)
    assert b["fitted_share"] == 0.3 and b["mae_no_boost"] == 6.0 and b["mae_fitted_share"] == 2.0, b  # 4-min cap
    print("selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main(sys.argv))
