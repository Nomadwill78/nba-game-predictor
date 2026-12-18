import json
import os
import time
from datetime import datetime
import pandas as pd
from nba_api.stats.endpoints import PlayerGameLogs, LeagueDashTeamStats
from nba_api.stats.static import teams

SEASON = "2026-27"
ROLLING_GAMES = 10
MIN_AVG_MINUTES = 18.0
BLOWOUT_THRESHOLD = 12.0
BLOWOUT_MIN_PENALTY = 2.5
GAMES_INPUT_FILE = "games_today.json"
OUTPUT_FILE = "player_projections.json"

CUSTOM_HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nba.com/",
    "Connection": "keep-alive",
}

def get_team_id_map():
    return {t["abbreviation"]: t["id"] for t in teams.get_teams()}

def fetch_team_advanced_metrics(season=SEASON):
    print("Fetching team Defensive Ratings and Pace...")
    stats = LeagueDashTeamStats(
        season=season,
        measure_type_detailed_defense="Advanced",
        headers=CUSTOM_HEADERS,
        timeout=30,
    ).get_data_frames()[0]

    league_avg_def = stats["DEF_RATING"].mean()
    league_avg_pace = stats["PACE"].mean()

    metrics = {}
    for _, row in stats.iterrows():
        metrics[row["TEAM_ID"]] = {
            "def_rtg": float(row["DEF_RATING"]),
            "pace": float(row["PACE"]),
            "def_mult": round(float(row["DEF_RATING"]) / league_avg_def, 4),
            "pace_mult": round(float(row["PACE"]) / league_avg_pace, 4),
        }
    return metrics

def fetch_rolling_player_logs(season=SEASON):
    print("Fetching player game logs...")
    logs = PlayerGameLogs(
        season_nullable=season,
        season_type_nullable="Regular Season",
        headers=CUSTOM_HEADERS,
        timeout=30,
    ).get_data_frames()[0]

    if logs.empty:
        return pd.DataFrame()

    logs["GAME_DATE"] = pd.to_datetime(logs["GAME_DATE"])
    logs = logs.sort_values(["PLAYER_ID", "GAME_DATE"], ascending=[True, False])
    recent = logs.groupby("PLAYER_ID").head(ROLLING_GAMES).copy()

    player_stats = []
    for player_id, group in recent.groupby("PLAYER_ID"):
        avg_min = group["MIN"].mean()
        total_min = group["MIN"].sum()
        if avg_min < MIN_AVG_MINUTES or total_min <= 0:
            continue

        player_stats.append({
            "player_id": int(player_id),
            "player_name": group["PLAYER_NAME"].iloc[0],
            "team_abbr": group["TEAM_ABBREVIATION"].iloc[0],
            "team_id": int(group["TEAM_ID"].iloc[0]),
            "base_min": round(float(group.head(5)["MIN"].mean()), 1),
            "ppm": round(float(group["PTS"].sum() / total_min), 4),
            "rpm": round(float(group["REB"].sum() / total_min), 4),
            "apm": round(float(group["AST"].sum() / total_min), 4),
            "last5_pts": group.head(5)["PTS"].astype(int).tolist(),
            "last5_reb": group.head(5)["REB"].astype(int).tolist(),
            "last5_ast": group.head(5)["AST"].astype(int).tolist(),
        })

    return pd.DataFrame(player_stats)

def load_todays_games():
    if os.path.exists(GAMES_INPUT_FILE):
        with open(GAMES_INPUT_FILE, "r") as f:
            return json.load(f)
    print(f"Warning: {GAMES_INPUT_FILE} not found.")
    return []

def build_player_projections():
    games = load_todays_games()
    if not games:
        print("No games scheduled or loaded.")
        return

    team_map = get_team_id_map()
    team_metrics = fetch_team_advanced_metrics()
    time.sleep(0.8)
    player_df = fetch_rolling_player_logs()

    if player_df.empty:
        print("No player logs returned.")
        return

    projections = []
    for idx, game in enumerate(games):
        away_abbr = game.get("away")
        home_abbr = game.get("home")
        proj_margin = float(game.get("proj_margin", 0.0))

        away_id = team_map.get(away_abbr)
        home_id = team_map.get(home_abbr)
        if not away_id or not home_id:
            continue

        away_m = team_metrics.get(away_id, {"def_mult": 1.0, "pace_mult": 1.0})
        home_m = team_metrics.get(home_id, {"def_mult": 1.0, "pace_mult": 1.0})
        game_pace_factor = round((away_m["pace_mult"] + home_m["pace_mult"]) / 2, 4)
        is_blowout = abs(proj_margin) >= BLOWOUT_THRESHOLD

        slate_players = player_df[player_df["team_abbr"].isin([away_abbr, home_abbr])]
        for _, p in slate_players.iterrows():
            is_home = p["team_abbr"] == home_abbr
            opp_abbr = away_abbr if is_home else home_abbr
            opp_def_mult = away_m["def_mult"] if is_home else home_m["def_mult"]
            adj_min = max(12.0, p["base_min"] - (BLOWOUT_MIN_PENALTY if is_blowout else 0.0))
            env_mult = round((opp_def_mult * 0.65) + (game_pace_factor * 0.35), 4)

            projections.append({
                "game_idx": idx,
                "matchup": f"{away_abbr} @ {home_abbr}",
                "player": p["player_name"],
                "team": p["team_abbr"],
                "opp": opp_abbr,
                "base_min": p["base_min"],
                "proj_min": round(adj_min, 1),
                "blowout_applied": is_blowout,
                "ppm": p["ppm"],
                "rpm": p["rpm"],
                "apm": p["apm"],
                "def_mult": env_mult,
                "proj_pts": round(adj_min * p["ppm"] * env_mult, 1),
                "proj_reb": round(adj_min * p["rpm"] * game_pace_factor, 1),
                "proj_ast": round(adj_min * p["apm"] * env_mult, 1),
                "last5_pts": p["last5_pts"],
                "last5_reb": p["last5_reb"],
                "last5_ast": p["last5_ast"],
            })

    payload = {
        "updated_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "season": SEASON,
        "count": len(projections),
        "projections": projections,
    }

    with open(OUTPUT_FILE, "w") as f:
        json.dump(payload, f, indent=2)

    print(f"Saved {len(projections)} player projections to {OUTPUT_FILE}.")

if __name__ == "__main__":
    build_player_projections()
