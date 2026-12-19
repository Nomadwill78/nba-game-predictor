import json
from datetime import datetime
from nba_api.stats.endpoints import ScoreboardV2, LeagueDashTeamStats
from nba_api.stats.static import teams

SEASON = "2026-27"
HOME_EDGE = 2.5
NET_WEIGHT = 1.0
OUTPUT_FILE = "games_today.json"
WEIGHTS_FILE = "weights.json"

try:
    from scripts.supabase_client import get_client
except ImportError:
    get_client = None


def load_weights():
    """Read tuned weights from weights.json; fall back to site defaults."""
    home_edge, net_weight = HOME_EDGE, NET_WEIGHT
    try:
        with open(WEIGHTS_FILE) as f:
            weights = json.load(f)
        home_edge = float(weights["home_court_edge"])
        net_weight = float(weights["net_rating_weight"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return home_edge, net_weight


def log_predictions(games_out, game_date):
    """Upsert predictions into Supabase; no-op if secrets are unset.

    Existing rows (same game_id) are left untouched, so re-runs never
    overwrite a prediction that was already logged.
    """
    if get_client is None:
        print("WARNING: Supabase helper unavailable; skipping prediction logging.")
        return
    client = get_client()
    if client is None:
        return
    rows = [
        {
            "game_id": g["game_id"],
            "game_date": game_date,
            "home_team": g["home"],
            "away_team": g["away"],
            "home_net": g["home_net"],
            "away_net": g["away_net"],
            "home_b2b": g["home_b2b"],
            "away_b2b": g["away_b2b"],
            "predicted_margin": g["proj_margin"],
        }
        for g in games_out
        if g.get("game_id")
    ]
    try:
        client.insert_ignore_duplicates("nba_predictions", rows, on_conflict="game_id")
        print(f"Logged {len(rows)} prediction(s) to Supabase (duplicates ignored).")
    except Exception as exc:  # never let logging break the pipeline
        print(f"WARNING: Supabase prediction logging failed: {exc}")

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

    home_edge, net_weight = load_weights()

    games_out = []
    for _, g in games_df.iterrows():
        home_id = int(g["HOME_TEAM_ID"])
        away_id = int(g["VISITOR_TEAM_ID"])
        home_abbr = abbr_map.get(home_id, "HOME")
        away_abbr = abbr_map.get(away_id, "AWAY")

        home_net = net_map.get(home_id, 0.0)
        away_net = net_map.get(away_id, 0.0)
        proj_margin = round((home_net - away_net) * net_weight + home_edge, 1)

        games_out.append({
            "game_id": str(g["GAME_ID"]),
            "game_date": today_str,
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
    log_predictions(games_out, today_str)

if __name__ == "__main__":
    build_todays_games()
