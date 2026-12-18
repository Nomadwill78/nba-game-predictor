import json
from datetime import datetime
from nba_api.stats.endpoints import ScoreboardV2, LeagueDashTeamStats
from nba_api.stats.static import teams

SEASON = "2026-27"
HOME_EDGE = 2.5
OUTPUT_FILE = "games_today.json"

CUSTOM_HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.nba.com/",
    "Connection": "keep-alive",
}

def build_todays_games():
    today_str = datetime.now().strftime("%Y-%m-%d")
    print(f"Fetching NBA slate and Net Ratings for {today_str}...")

    # Map team_id -> abbreviation using static teams list
    abbr_map = {t["id"]: t["abbreviation"] for t in teams.get_teams()}

    # Fetch team Net Ratings
    team_stats = LeagueDashTeamStats(
        season=SEASON,
        measure_type_detailed_defense="Advanced",
        headers=CUSTOM_HEADERS,
        timeout=30,
    ).get_data_frames()[0]

    net_map = {}
    for _, row in team_stats.iterrows():
        tid = int(row["TEAM_ID"])
        net_map[tid] = round(float(row["NET_RATING"]), 2)

    # Fetch today's games
    board = ScoreboardV2(game_date=today_str, headers=CUSTOM_HEADERS, timeout=30)
    games_df = board.get_data_frames()[0]

    games_out = []
    for _, g in games_df.iterrows():
        home_id = int(g["HOME_TEAM_ID"])
        away_id = int(g["VISITOR_TEAM_ID"])
        home_abbr = abbr_map.get(home_id, "HOME")
        away_abbr = abbr_map.get(away_id, "AWAY")

        home_net = net_map.get(home_id, 0.0)
        away_net = net_map.get(away_id, 0.0)
        proj_margin = round((home_net - away_net) + HOME_EDGE, 1)

        games_out.append({
            "away": away_abbr,
            "home": home_abbr,
            "away_net": away_net,
            "home_net": home_net,
            "away_b2b": False,
            "home_b2b": False,
            "proj_margin": proj_margin,
        })

    with open(OUTPUT_FILE, "w") as f:
        json.dump(games_out, f, indent=2)

    print(f"Saved {len(games_out)} games to {OUTPUT_FILE}.")

if __name__ == "__main__":
    build_todays_games()
