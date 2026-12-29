"""Fill in box-score actuals for past player prop projections.

Finds nba_prop_predictions rows that are ungraded and dated before today,
pulls that date's player game logs, and records actual, error and graded_at.
A player whose team played but who has no log line (did not play) is marked
graded with no actual, so it never counts toward accuracy.
Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY. `--selftest` checks offline.
"""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import nba_common as nc  # noqa: E402

SEASON = "2026-27"
STATS = ("PTS", "REB", "AST")
HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nba.com/",
    "Connection": "keep-alive",
}


def extract_actuals(df):
    """Game-log frame -> ({player_id: {stat: value}}, {team_abbr that played})."""
    need = {"PLAYER_ID", "TEAM_ABBREVIATION", *STATS}
    if df is None or not need <= set(df.columns):
        nc.warn(f"player game log columns changed: {None if df is None else list(df.columns)}")
        return {}, set()
    actuals = {int(r["PLAYER_ID"]): {s: float(r[s]) for s in STATS} for _, r in df.iterrows()}
    return actuals, {str(t) for t in df["TEAM_ABBREVIATION"]}


def grade_rows(pending, actuals, teams_played, now_iso):
    """Pure: pending prop rows -> upsert payload (skips rows we can't judge yet)."""
    out = []
    for r in pending:
        got = actuals.get(int(r["player_id"]))
        if got is not None:
            actual = got[r["stat"]]
            out.append({"game_date": r["game_date"], "player_id": r["player_id"], "stat": r["stat"],
                        "actual": actual, "error": round(actual - float(r["projection"]), 2),
                        "graded_at": now_iso})
        elif r.get("team") in teams_played:  # team played, player has no line: DNP
            out.append({"game_date": r["game_date"], "player_id": r["player_id"], "stat": r["stat"],
                        "actual": None, "error": None, "graded_at": now_iso})
    return out


def line_record(rows):
    """Graded rows with a book line -> how often the model's side of the line was right.

    The model's side is over when its projection is above the line. Returns
    {n, right, share, over_n, over_right} (share None when there are no rows).
    """
    rows = [r for r in rows if r.get("book_line") is not None and r.get("actual") is not None
            and r.get("projection") is not None and float(r["projection"]) != float(r["book_line"])]
    right = over_n = over_right = 0
    for r in rows:
        over = float(r["projection"]) > float(r["book_line"])
        hit = (float(r["actual"]) > float(r["book_line"])) == over
        right += hit
        if over:
            over_n += 1
            over_right += hit
    return {"n": len(rows), "right": right, "share": round(right / len(rows), 3) if rows else None,
            "over_n": over_n, "over_right": over_right}


def fetch_day_logs(date_str):
    from nba_api.stats.endpoints import PlayerGameLogs

    d = datetime.strptime(date_str, "%Y-%m-%d").strftime("%m/%d/%Y")
    return PlayerGameLogs(
        season_nullable=SEASON, season_type_nullable="Regular Season",
        date_from_nullable=d, date_to_nullable=d, headers=HEADERS, timeout=30,
    ).get_data_frames()[0]


def espn_day_frame(player_rows, name_to_id):
    """ESPN box-score player rows -> frame shaped like PlayerGameLogs (for extract_actuals).

    Ids match espn_players.fetch_player_data: nba_api's id by name, else an
    offset ESPN id, so they line up with the projections that were saved.
    """
    import pandas as pd
    import espn_players

    recs = []
    for r in player_rows:
        pid = name_to_id.get(nc.norm_name(r["player"]))
        if not pid:
            try:
                pid = espn_players.ESPN_ID_OFFSET + int(r.get("espn_id") or 0)
            except ValueError:
                continue
        recs.append({"PLAYER_ID": pid, "TEAM_ABBREVIATION": r["team"],
                     "PTS": float(r["pts"]), "REB": float(r["reb"]), "AST": float(r["ast"])})
    return pd.DataFrame(recs, columns=["PLAYER_ID", "TEAM_ABBREVIATION", *STATS])


def fetch_espn_day(date_str):
    """Box scores for one day's finished games from ESPN (stats.nba.com blocks GitHub)."""
    from datetime import date as _date
    import espn_data
    import espn_players

    games = [g for g in espn_data.fetch_games(_date.fromisoformat(date_str)) if g["completed"] and g["event_id"]]
    rows = []
    for g in games:
        players, _teams = espn_players.parse_box_score(espn_players.fetch_summary(g["event_id"]))
        rows += players
    return espn_day_frame(rows, espn_players.nba_player_ids())


def main():
    cfg = nc.supabase_config()
    if cfg is None:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", file=sys.stderr)
        return 1
    today = datetime.now(timezone.utc).date().isoformat()
    pending = nc.sb_get_all(cfg, "nba_prop_predictions", select="game_date,player_id,stat,team,projection",
                            graded_at="is.null", game_date=f"lt.{today}")
    if not pending:
        print("No ungraded past prop projections.")
        return 0
    by_date = {}
    for r in pending:
        by_date.setdefault(r["game_date"], []).append(r)

    now_iso = datetime.now(timezone.utc).isoformat()
    graded = problems = 0
    stats_down = False  # stop asking stats.nba.com after its first failure
    for date_str, rows in sorted(by_date.items()):
        frame = None
        if not stats_down:
            try:
                frame = fetch_day_logs(date_str)
            except Exception as exc:  # noqa: BLE001
                nc.warn(f"stats.nba.com did not return box scores ({exc}); using ESPN from here on.")
                stats_down = True
        if frame is None:
            try:
                frame = fetch_espn_day(date_str)
            except Exception as exc:  # noqa: BLE001
                nc.warn(f"could not fetch box scores for {date_str} ({exc}); will retry next run.")
                problems += 1
                continue
        actuals, teams_played = extract_actuals(frame)
        payload = grade_rows(rows, actuals, teams_played, now_iso)
        if not payload:
            continue
        try:
            nc.sb_upsert(cfg, "nba_prop_predictions", payload, "game_date,player_id,stat")
            graded += len(payload)
        except Exception as exc:  # noqa: BLE001
            nc.warn(f"could not save prop grades for {date_str} ({exc}).")
            problems += 1
    print(f"Graded {graded} prop projection(s); {problems} problem(s).")
    try:
        lined = nc.sb_get_all(cfg, "nba_prop_predictions", select="projection,actual,book_line",
                              book_line="not.is.null", actual="not.is.null")
        rec = line_record(lined)
        if rec["n"]:
            print(f"Against the book's points line: model's side right {rec['right']} of {rec['n']} "
                  f"({rec['share']:.0%}); overs {rec['over_right']} of {rec['over_n']}. "
                  "About 52.4% is break-even at -110.")
    except Exception as exc:  # noqa: BLE001 - extra summary, needs the v5 schema columns
        nc.warn(f"could not read book lines ({exc}).")
    return 1 if problems and not graded else 0


def selftest():
    import pandas as pd

    df = pd.DataFrame([{"PLAYER_ID": 1, "TEAM_ABBREVIATION": "BOS", "PTS": 30, "REB": 5, "AST": 7}])
    actuals, played = extract_actuals(df)
    pending = [
        {"game_date": "2026-12-01", "player_id": 1, "stat": "PTS", "team": "BOS", "projection": 24.0},
        {"game_date": "2026-12-01", "player_id": 2, "stat": "PTS", "team": "BOS", "projection": 10.0},  # DNP
        {"game_date": "2026-12-01", "player_id": 3, "stat": "PTS", "team": "LAL", "projection": 10.0},  # not played yet
    ]
    out = grade_rows(pending, actuals, played, "now")
    assert len(out) == 2, out
    assert out[0]["actual"] == 30.0 and out[0]["error"] == 6.0, out[0]
    assert out[1]["actual"] is None and out[1]["graded_at"] == "now", out[1]
    assert extract_actuals(df.drop(columns=["PTS"])) == ({}, set())
    rec = line_record([{"projection": 25, "book_line": 22.5, "actual": 30},   # over, right
                       {"projection": 18, "book_line": 22.5, "actual": 25},   # under, wrong
                       {"projection": 20, "book_line": None, "actual": 10}])  # no line: left out
    assert rec == {"n": 2, "right": 1, "share": 0.5, "over_n": 1, "over_right": 1}, rec
    print("selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
