import json
import os
import sys
import time
from datetime import datetime
import pandas as pd
from nba_api.stats.endpoints import PlayerGameLogs, LeagueDashTeamStats
from nba_api.stats.static import teams

import minutes
import nba_common as nc
import espn_players

SEASON = "2026-27"
ROLLING_GAMES = 10
MIN_AVG_MINUTES = 18.0
BLOWOUT_THRESHOLD = 12.0
BLOWOUT_MIN_PENALTY = 2.5
# Share of an injured rotation player's minutes added on top of each remaining
# rotation player's projection. It was 0.7, but scripts/benchmark_minutes.py
# found the remaining rotation players get only about 6% more (fitted 0.061 over
# 689 player games, Dec 15-28): most of those minutes go to the bench, and recent
# games already show the new rotation. At 0.7 the boost averaged +3.4 minutes and
# made the minutes miss worse (4.88 vs 4.44 with no boost; 4.39 at 0.06).
MINUTES_REDISTRIBUTED = 0.06
MAX_MIN_BOOST = 4.0          # cap on extra minutes for any one teammate
MAX_PROJ_MIN = 38.0          # boosted minutes never push a player past this (unless already above)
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
    newest = logs["GAME_DATE"].max().date()
    logs = logs.sort_values(["PLAYER_ID", "GAME_DATE"], ascending=[True, False])
    recent = logs.groupby("PLAYER_ID").head(ROLLING_GAMES).copy()
    team_dates = {t: {d.date().isoformat() for d in grp["GAME_DATE"]}
                  for t, grp in logs.groupby("TEAM_ABBREVIATION")}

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
            # Minutes model (minutes.py); base_min_last5 is the old plain average.
            "base_min": minutes.project_minutes(
                [{"min": float(m), "date": d.date().isoformat(), "team": t}
                 for m, d, t in zip(group["MIN"], group["GAME_DATE"], group["TEAM_ABBREVIATION"])],
                team_dates.get(group["TEAM_ABBREVIATION"].iloc[0])),
            "base_min_last5": round(float(group.head(5)["MIN"].mean()), 1),
            "ppm": round(float(group["PTS"].sum() / total_min), 4),
            "rpm": round(float(group["REB"].sum() / total_min), 4),
            "apm": round(float(group["AST"].sum() / total_min), 4),
            "last5_pts": group.head(5)["PTS"].astype(int).tolist(),
            "last5_reb": group.head(5)["REB"].astype(int).tolist(),
            "last5_ast": group.head(5)["AST"].astype(int).tolist(),
        })

    df = pd.DataFrame(player_stats)
    df.attrs["newest_game_date"] = newest
    return df

def injury_context(player_df, injuries):
    """Per-team minutes redistribution and per-player injury status.

    Returns (out_names, status_by_player, boost_ratio_by_team):
      out_names           {(team, norm_name)} for players ruled out (not projected)
      status_by_player    {(team, norm_name): status} for anyone with an injury tag
      boost_ratio_by_team {team: extra minutes per base minute for remaining players}
    """
    out_names, status_by_player, boost = set(), {}, {}
    for team, entries in injuries.items():
        for name, status in entries:
            status_by_player[(team, name)] = status
            if nc.status_weight(status) >= 1.0:
                out_names.add((team, name))
    for team, grp in player_df.groupby("team_abbr"):
        names = {nc.norm_name(n): m for n, m in zip(grp["player_name"], grp["base_min"])}
        out_min = sum(m for n, m in names.items() if (team, n) in out_names)
        rest_min = sum(m for n, m in names.items() if (team, n) not in out_names)
        if out_min > 0 and rest_min > 0:
            boost[team] = out_min * MINUTES_REDISTRIBUTED / rest_min
    return out_names, status_by_player, boost


def log_props(projections, game_date):
    """Upsert each PTS/REB/AST projection into nba_prop_predictions. Never raises."""
    cfg = nc.supabase_config()
    if cfg is None or not projections:
        return
    rows = []
    for p in projections:
        for stat, key in (("PTS", "proj_pts"), ("REB", "proj_reb"), ("AST", "proj_ast")):
            rows.append({
                "game_date": game_date, "player_id": p["player_id"], "player": p["player"],
                "team": p["team"], "opp": p["opp"], "stat": stat,
                "proj_min": p["proj_min"], "projection": p[key],
            })
    try:
        nc.sb_upsert(cfg, "nba_prop_predictions", rows, "game_date,player_id,stat")
        print(f"Logged {len(rows)} prop projections to Supabase.")
    except Exception as exc:  # noqa: BLE001 - must never break the run
        print(f"WARNING: could not log prop projections ({exc}).", file=sys.stderr)


def load_todays_games():
    if os.path.exists(GAMES_INPUT_FILE):
        with open(GAMES_INPUT_FILE, "r") as f:
            return json.load(f)
    print(f"Warning: {GAMES_INPUT_FILE} not found.")
    return []

STALE_DAYS = 4  # stats.nba.com logs older than this count as stale


def logs_are_stale(newest_game_date, today, max_days=STALE_DAYS):
    """True when the newest game in the logs is more than max_days before today."""
    if newest_game_date is None:
        return True
    return (today - newest_game_date).days > max_days


def fetch_espn_inputs(games, team_map):
    slate = {g.get("away") for g in games} | {g.get("home") for g in games}
    slate.discard(None)
    metrics, players = espn_players.fetch_player_data(
        slate, nc.game_day().date(), team_map, ROLLING_GAMES, MIN_AVG_MINUTES)
    return metrics, pd.DataFrame(players)


def load_player_inputs(games, team_map, nba_fetch=None, espn_fetch=None):
    """(team_metrics, player_df, source). stats.nba.com first, ESPN when it fails or is stale."""
    nba_fetch = nba_fetch or fetch_nba_inputs
    espn_fetch = espn_fetch or fetch_espn_inputs
    reason = None
    try:
        team_metrics, player_df, newest = nba_fetch()
        if player_df.empty:
            reason = "stats.nba.com returned no player logs"
        elif logs_are_stale(newest, nc.game_day().date()):
            reason = f"stats.nba.com logs are stale (newest game {newest})"
        else:
            return team_metrics, player_df, "stats.nba.com"
    except Exception as exc:  # noqa: BLE001
        reason = f"stats.nba.com unavailable ({exc})"
    print(f"WARNING: {reason}; using ESPN box scores instead.", file=sys.stderr)
    try:
        team_metrics, player_df = espn_fetch(games, team_map)
        return team_metrics, player_df, "ESPN"
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: ESPN backup failed too ({exc}).", file=sys.stderr)
        return {}, pd.DataFrame(), "none"


def fetch_nba_inputs():
    """(team_metrics, player_df, newest game date) from stats.nba.com. Raises on failure."""
    team_metrics = fetch_team_advanced_metrics()
    time.sleep(0.8)
    player_df = fetch_rolling_player_logs()
    newest = player_df.attrs.get("newest_game_date") if not player_df.empty else None
    return team_metrics, player_df, newest


def build_player_projections():
    games = load_todays_games()
    if not games:
        print("No games scheduled or loaded.")
        return

    team_map = get_team_id_map()
    team_metrics, player_df, source = load_player_inputs(games, team_map)
    if player_df.empty:
        print(f"No player logs returned; {OUTPUT_FILE} left unchanged.")
        return
    print(f"Player stats source: {source}.")

    injuries = nc.fetch_injuries()
    out_names, status_by_player, boost_ratio = injury_context(player_df, injuries)
    if out_names:
        print(f"Excluding {len(out_names)} injured player(s) ruled out.")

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
            pkey = (p["team_abbr"], nc.norm_name(p["player_name"]))
            if pkey in out_names:
                continue  # ruled out: don't project
            is_home = p["team_abbr"] == home_abbr
            opp_abbr = away_abbr if is_home else home_abbr
            opp_def_mult = away_m["def_mult"] if is_home else home_m["def_mult"]
            min_boost = min(MAX_MIN_BOOST, p["base_min"] * boost_ratio.get(p["team_abbr"], 0.0))
            min_boost = max(0.0, min(min_boost, max(p["base_min"], MAX_PROJ_MIN) - p["base_min"]))
            adj_min = max(12.0, p["base_min"] + min_boost - (BLOWOUT_MIN_PENALTY if is_blowout else 0.0))
            env_mult = round((opp_def_mult * 0.65) + (game_pace_factor * 0.35), 4)

            projections.append({
                "game_idx": idx,
                "player_id": int(p["player_id"]),
                "matchup": f"{away_abbr} @ {home_abbr}",
                "player": p["player_name"],
                "team": p["team_abbr"],
                "opp": opp_abbr,
                "base_min": p["base_min"],
                "base_min_last5": p.get("base_min_last5"),
                "proj_min": round(adj_min, 1),
                "blowout_applied": is_blowout,
                "min_boost": round(min_boost, 1),
                "inj_status": status_by_player.get(pkey, ""),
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
    log_props(projections, nc.game_day().strftime("%Y-%m-%d"))

if __name__ == "__main__":
    build_player_projections()
