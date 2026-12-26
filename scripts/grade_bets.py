"""Grade past bets in nba_bets and rewrite bet_history.json.

Runs in the nightly job after grade_props.py. Game legs are graded from
ESPN's final scores; player legs from the box-score actuals grade_props.py
saved in nba_prop_predictions (a player who didn't play voids the leg).
Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY. `--selftest` checks offline.
"""
import os
import sys
from datetime import date, datetime, timezone

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bet_tracker as bt  # noqa: E402
import espn_data  # noqa: E402
import nba_common as nc  # noqa: E402
from paper_bets import export_history  # noqa: E402


def prop_actuals_for(cfg, day):
    """{(player_id, stat): actual or None} for graded projections on `day`."""
    rows = nc.sb_get_all(cfg, "nba_prop_predictions", select="player_id,stat,actual,graded_at",
                         game_date=f"eq.{day}", graded_at="not.is.null")
    return {(int(r["player_id"]), r["stat"]): (None if r.get("actual") is None else float(r["actual"])) for r in rows}


def main():
    cfg = nc.supabase_config()
    if cfg is None:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", file=sys.stderr)
        return 1
    today = datetime.now(timezone.utc).date()
    pending = nc.sb_get_all(cfg, "nba_bets", select="*", status="eq.pending", bet_date=f"lt.{today.isoformat()}")
    by_date = {}
    for b in pending:
        by_date.setdefault(str(b["bet_date"])[:10], []).append(b)

    graded = problems = 0
    for day, bets in sorted(by_date.items()):
        try:
            finals = espn_data.finals_by_matchup(espn_data.fetch_games(date.fromisoformat(day)))
        except Exception as exc:  # noqa: BLE001
            nc.warn(f"could not fetch final scores for {day} ({exc}); game legs wait for the next run.")
            finals = {}
            problems += 1
        try:
            actuals = prop_actuals_for(cfg, day)
        except Exception as exc:  # noqa: BLE001
            nc.warn(f"could not read prop results for {day} ({exc}).")
            actuals = {}
            problems += 1
        for b in bets:
            upd = bt.grade_bet(b, finals, actuals, today=today)
            if upd["status"] == "pending" and upd["legs"] == b.get("legs"):
                continue
            try:
                nc.sb_patch(cfg, "nba_bets", {"id": b["id"]},
                            {**upd, "updated_at": datetime.now(timezone.utc).isoformat()})
                if upd["status"] != "pending":
                    graded += 1
                    print(f"{day} {b['label']}: {upd['status']} ({upd['profit']:+.2f})")
            except Exception as exc:  # noqa: BLE001
                nc.warn(f"could not save grade for bet {b['id']} ({exc}).")
                problems += 1
    print(f"Graded {graded} bet(s); {problems} problem(s).")
    export_history(cfg)
    return 1 if problems and not graded else 0


def selftest():
    game = bt.choose_game_bet([{"away": "AAA", "home": "BBB", "proj_margin": 6, "home_ml": -150, "away_ml": 130}])
    upd = bt.grade_bet({**game, "bet_date": "2026-12-01", "stake": 10}, {("BBB", "AAA"): (110, 100)}, {},
                       today=date(2026, 12, 2))
    assert upd["status"] == "won" and upd["profit"] == 6.67, upd
    print("selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
