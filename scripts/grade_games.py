"""Fill in final scores for past predictions so update_weights.py can grade them.

Finds nba_predictions rows with no actual_margin and a game_date before today,
looks up that date's final scores via nba_api (or ESPN when stats.nba.com does
not answer, as from GitHub's servers), and patches the actual_* columns.
Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from the environment.
`--selftest` checks the score parsing offline.
"""
import os
import sys
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import espn_data  # noqa: E402
import nba_common as nc  # noqa: E402

TIMEOUT = 15.0
FINAL_STATUS = 3  # GAME_STATUS_ID for a finished game

HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nba.com/",
    "Connection": "keep-alive",
}


def warn(msg):
    print(f"WARNING: {msg}", file=sys.stderr)


def extract_finals(header_df, line_df):
    """Return {game_id: (home_pts, away_pts)} for finished games only."""
    need_h = {"GAME_ID", "HOME_TEAM_ID", "VISITOR_TEAM_ID", "GAME_STATUS_ID"}
    need_l = {"GAME_ID", "TEAM_ID", "PTS"}
    if not need_h <= set(header_df.columns) or not need_l <= set(line_df.columns):
        warn(f"scoreboard columns changed; header={list(header_df.columns)} line={list(line_df.columns)}")
        return {}
    pts = {}
    for _, r in line_df.iterrows():
        if r["PTS"] is not None and r["PTS"] == r["PTS"]:  # not None / NaN
            pts[(str(r["GAME_ID"]), int(r["TEAM_ID"]))] = int(r["PTS"])
    out = {}
    for _, g in header_df.iterrows():
        if int(g["GAME_STATUS_ID"]) != FINAL_STATUS:
            continue
        gid = str(g["GAME_ID"])
        home = pts.get((gid, int(g["HOME_TEAM_ID"])))
        away = pts.get((gid, int(g["VISITOR_TEAM_ID"])))
        if home is not None and away is not None:
            out[gid] = (home, away)
    return out


def fetch_espn_finals(date_str):
    """{(home, away): (home_pts, away_pts)} for finished games, from ESPN."""
    return espn_data.finals_by_matchup(espn_data.fetch_games(date_str))


def score_for(row, nba_finals, espn_finals):
    """Final score for one prediction row from whichever source has it."""
    if nba_finals is not None:
        score = nba_finals.get(str(row["game_id"]))
        if score is not None:
            return score
    if espn_finals is not None:
        return espn_finals.get((row.get("home_team"), row.get("away_team")))
    return None


def fetch_finals(date_str):
    from nba_api.stats.endpoints import ScoreboardV2

    board = ScoreboardV2(game_date=date_str, headers=HEADERS, timeout=30)
    frames = board.get_data_frames()  # [GameHeader, LineScore, ...]
    return extract_finals(frames[0], frames[1])


def main():
    url = nc.clean_supabase_url(os.environ.get("SUPABASE_URL"))
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", file=sys.stderr)
        return 1
    base = f"{url}/rest/v1/nba_predictions"
    headers = {"apikey": key, "Content-Type": "application/json"}
    if not key.startswith("sb_"):  # new sb_secret_ keys are not JWTs: apikey only
        headers["Authorization"] = f"Bearer {key}"

    today = datetime.now(timezone.utc).date().isoformat()
    r = httpx.get(base, headers=headers, timeout=TIMEOUT, params={
        "select": "id,game_id,game_date,home_team,away_team",
        "actual_margin": "is.null",
        "game_date": f"lt.{today}",
    })
    r.raise_for_status()
    pending = r.json()
    if not pending:
        print("No ungraded past predictions.")
        return 0

    by_date = {}
    for row in pending:
        by_date.setdefault(row["game_date"], []).append(row)

    updated = failed = 0
    stats_down = False  # stop asking stats.nba.com after its first failure
    for date_str, rows in sorted(by_date.items()):
        nba_finals = espn_finals = None
        if not stats_down:
            try:
                nba_finals = fetch_finals(date_str)
            except Exception as exc:  # noqa: BLE001
                warn(f"stats.nba.com did not return scores ({exc}); using ESPN from here on.")
                stats_down = True
        if nba_finals is None or any(str(r["game_id"]) not in nba_finals for r in rows):
            try:
                espn_finals = fetch_espn_finals(date_str)
            except Exception as exc:  # noqa: BLE001
                if nba_finals is None:
                    warn(f"could not fetch scores for {date_str} ({exc}); will retry next run.")
                    failed += 1
                    continue
        for row in rows:
            score = score_for(row, nba_finals, espn_finals)
            if score is None:
                continue  # not final yet, postponed, or id not on that date
            home, away = score
            try:
                p = httpx.patch(base, headers={**headers, "Prefer": "return=minimal"},
                                params={"id": f"eq.{row['id']}"}, timeout=TIMEOUT,
                                json={"actual_home_score": home, "actual_away_score": away,
                                      "actual_margin": home - away})
                p.raise_for_status()
                updated += 1
            except Exception as exc:  # noqa: BLE001
                warn(f"could not save score for {row['game_id']} ({exc}).")
                failed += 1
    print(f"Scored {updated} game(s); {failed} problem(s).")
    return 1 if failed and not updated else 0


def selftest():
    import pandas as pd

    header = pd.DataFrame([
        {"GAME_ID": "001", "HOME_TEAM_ID": 1, "VISITOR_TEAM_ID": 2, "GAME_STATUS_ID": 3},
        {"GAME_ID": "002", "HOME_TEAM_ID": 3, "VISITOR_TEAM_ID": 4, "GAME_STATUS_ID": 2},
    ])
    line = pd.DataFrame([
        {"GAME_ID": "001", "TEAM_ID": 1, "PTS": 110}, {"GAME_ID": "001", "TEAM_ID": 2, "PTS": 101},
        {"GAME_ID": "002", "TEAM_ID": 3, "PTS": 50}, {"GAME_ID": "002", "TEAM_ID": 4, "PTS": 48},
    ])
    assert extract_finals(header, line) == {"001": (110, 101)}
    assert extract_finals(header.drop(columns=["GAME_STATUS_ID"]), line) == {}
    row = {"game_id": "2026-12-01_LAL_BOS", "home_team": "BOS", "away_team": "LAL"}
    assert score_for(row, {"001": (110, 101)}, {("BOS", "LAL"): (99, 98)}) == (99, 98)
    assert score_for({**row, "game_id": "001"}, {"001": (110, 101)}, None) == (110, 101)
    assert score_for(row, None, None) is None
    print("selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
