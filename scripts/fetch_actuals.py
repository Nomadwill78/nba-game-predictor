"""Fill in actual margins for finished games.

For a target date (CLI arg YYYY-MM-DD, default: yesterday in
America/Chicago), fetch final scores via nba_api ScoreboardV2 and PATCH
nba_predictions rows matching game_id where actual_margin is still null.
actual_margin = home_pts - away_pts (home-team perspective, matching
predicted_margin). Games that are not final are skipped.

No-ops with a warning if SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY are unset.
"""

import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

try:
    from scripts.supabase_client import get_client
except ImportError:  # run as `python scripts/fetch_actuals.py`
    from supabase_client import get_client

CUSTOM_HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nba.com/",
    "Connection": "keep-alive",
}


def default_target_date():
    """Yesterday in America/Chicago, as YYYY-MM-DD."""
    yesterday = datetime.now(ZoneInfo("America/Chicago")) - timedelta(days=1)
    return yesterday.strftime("%Y-%m-%d")


def fetch_final_margins(game_date):
    """Return {game_id: actual_margin} for final games on game_date."""
    from nba_api.stats.endpoints import ScoreboardV2

    board = ScoreboardV2(game_date=game_date, headers=CUSTOM_HEADERS, timeout=30)
    frames = board.get_data_frames()
    games_df, line_score_df = frames[0], frames[1]

    # LineScore: one row per team per game, with PTS.
    pts_by_game_team = {}
    for _, row in line_score_df.iterrows():
        if row["PTS"] is None:
            continue
        pts_by_game_team[(str(row["GAME_ID"]), int(row["TEAM_ID"]))] = float(row["PTS"])

    margins = {}
    for _, g in games_df.iterrows():
        game_id = str(g["GAME_ID"])
        # GAME_STATUS_ID: 1 = not started, 2 = in progress, 3 = final.
        is_final = int(g["GAME_STATUS_ID"]) == 3 or "final" in str(
            g.get("GAME_STATUS_TEXT", "")
        ).lower()
        if not is_final:
            continue
        home_pts = pts_by_game_team.get((game_id, int(g["HOME_TEAM_ID"])))
        away_pts = pts_by_game_team.get((game_id, int(g["VISITOR_TEAM_ID"])))
        if home_pts is None or away_pts is None:
            continue
        margins[game_id] = home_pts - away_pts
    return margins


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    game_date = argv[0] if argv else default_target_date()

    client = get_client()
    if client is None:
        return

    margins = fetch_final_margins(game_date)
    if not margins:
        print(f"No final games found for {game_date}; nothing to update.")
        return

    updated = 0
    for game_id, actual_margin in margins.items():
        # Only fill rows that have no actual yet, so re-runs are harmless.
        client.patch(
            "nba_predictions",
            params={"game_id": f"eq.{game_id}", "actual_margin": "is.null"},
            payload={"actual_margin": actual_margin},
        )
        updated += 1
    print(f"Set actual_margin for up to {updated} game(s) from {game_date}.")


if __name__ == "__main__":
    main()
