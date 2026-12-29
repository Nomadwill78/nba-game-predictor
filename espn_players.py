"""ESPN backup for player stats and team defense/pace (used by fetch_player_props.py).

stats.nba.com does not answer requests from GitHub's servers, so the player
props step had nothing to work with after Dec 18. ESPN's public game summaries
carry full box scores and answer from anywhere. This module reads the box
scores of each team's recent games and returns the same two things
fetch_player_props.py used to get from stats.nba.com:

  team metrics  {nba_team_id: {def_rtg, pace, def_mult, pace_mult}}
  player frame  one row per player with base_min, ppm/rpm/apm and last-5 lists

Possessions are estimated from the box score (FGA - OREB + TO + 0.44 * FTA),
so defensive rating and pace are approximations built from the same games.

Parsers are pure (no network) so they can be unit tested offline.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import minutes
import nba_common as nc
import espn_data as ed

SUMMARY_URL = f"{nc.ESPN_BASE}/summary"
MAX_DAYS_BACK = 40
FETCH_WORKERS = 6

# Box score column names, by ESPN "key" and by label.
_COLS = {
    "min": ("minutes", "MIN"),
    "pts": ("points", "PTS"),
    "reb": ("rebounds", "REB"),
    "ast": ("assists", "AST"),
    "fg": ("fieldGoalsMade-fieldGoalsAttempted", "FG"),
    "ft": ("freeThrowsMade-freeThrowsAttempted", "FT"),
    "oreb": ("offensiveRebounds", "OREB"),
    "to": ("turnovers", "TO"),
}


def _num(value):
    """'34' -> 34.0, '34:12' -> 34.2, '--' or '' -> None."""
    if value is None:
        return None
    s = str(value).strip()
    if ":" in s:
        mm, _, ss = s.partition(":")
        try:
            return float(mm) + float(ss) / 60.0
        except ValueError:
            return None
    try:
        return float(s)
    except ValueError:
        return None


def _attempts(value):
    """'40-85' -> 85.0 (the attempts half of a made-attempted pair)."""
    if value is None or "-" not in str(value):
        return None
    return _num(str(value).split("-")[-1])


def _col_index(block):
    """{our_name: index} for one box score statistics block."""
    keys = block.get("keys") or []
    labels = block.get("labels") or block.get("names") or []
    idx = {}
    for name, (key, label) in _COLS.items():
        if key in keys:
            idx[name] = keys.index(key)
        elif label in labels:
            idx[name] = labels.index(label)
    return idx


def _cell(stats, idx, name):
    i = idx.get(name)
    if i is None or i >= len(stats):
        return None
    return stats[i]


def parse_box_score(summary_json):
    """ESPN summary payload -> (player_rows, team_rows), or ([], []) if unusable.

    player_rows: {espn_id, player, team, min, pts, reb, ast} for players who played.
    team_rows:   {team, opp, pts, poss} for both sides (poss may be None).
    """
    box = (summary_json or {}).get("boxscore") or {}
    players, teams = [], {}
    for side in box.get("players") or []:
        try:
            team = nc.norm_abbr(side["team"]["abbreviation"])
            block = (side.get("statistics") or [])[0]
        except (KeyError, IndexError, TypeError):
            continue
        idx = _col_index(block)
        if not {"min", "pts", "reb", "ast"} <= set(idx):
            continue
        tot = {"pts": 0.0, "fga": 0.0, "fta": 0.0, "oreb": 0.0, "to": 0.0, "have_poss": True}
        for a in block.get("athletes") or []:
            stats = a.get("stats") or []
            if a.get("didNotPlay") or not stats:
                continue
            mins = _num(_cell(stats, idx, "min"))
            pts, reb, ast = (_num(_cell(stats, idx, k)) for k in ("pts", "reb", "ast"))
            if mins is None or pts is None:
                continue
            tot["pts"] += pts
            fga, fta = _attempts(_cell(stats, idx, "fg")), _attempts(_cell(stats, idx, "ft"))
            oreb, to = _num(_cell(stats, idx, "oreb")), _num(_cell(stats, idx, "to"))
            if None in (fga, fta, oreb, to):
                tot["have_poss"] = False
            else:
                tot["fga"] += fga
                tot["fta"] += fta
                tot["oreb"] += oreb
                tot["to"] += to
            if mins <= 0:
                continue
            ath = a.get("athlete") or {}
            players.append({
                "espn_id": str(ath.get("id", "")), "player": ath.get("displayName") or ath.get("shortName") or "",
                "team": team, "min": mins, "pts": pts, "reb": reb or 0.0, "ast": ast or 0.0,
            })
        poss = tot["fga"] - tot["oreb"] + tot["to"] + 0.44 * tot["fta"] if tot["have_poss"] else None
        teams[team] = {"team": team, "pts": tot["pts"], "poss": poss if poss and poss > 0 else None}
    if len(teams) != 2:
        return [], []
    a, b = list(teams)
    teams[a]["opp"], teams[b]["opp"] = b, a
    return players, list(teams.values())


def team_metrics(team_games):
    """[{team, opp, pts, poss, date}] (both sides of each game) -> {abbr: metrics}.

    Defensive rating = points allowed per 100 opponent possessions; pace =
    possessions per game. Multipliers are relative to the average of every
    team-game in the input. Teams without possession data are left out
    (fetch_player_props.py treats a missing team as average).
    """
    rows = [r for r in team_games if r.get("poss")]
    if not rows:
        return {}
    by_game = {}
    for r in rows:
        by_game.setdefault((r["date"], r["team"], r["opp"]), r)
    allowed = {}
    for (day, team, opp), r in by_game.items():
        o = by_game.get((day, opp, team))
        if o is None:
            continue
        allowed.setdefault(team, []).append((o["pts"], o["poss"], r["poss"]))
    if not allowed:
        return {}
    all_drtg = [100 * p / q for vals in allowed.values() for p, q, _ in vals]
    all_pace = [own for vals in allowed.values() for _, _, own in vals]
    lg_drtg, lg_pace = sum(all_drtg) / len(all_drtg), sum(all_pace) / len(all_pace)
    out = {}
    for team, vals in allowed.items():
        drtg = 100 * sum(p for p, _, _ in vals) / sum(q for _, q, _ in vals)
        pace = sum(own for _, _, own in vals) / len(vals)
        out[team] = {
            "def_rtg": round(drtg, 2), "pace": round(pace, 2),
            "def_mult": round(drtg / lg_drtg, 4), "pace_mult": round(pace / lg_pace, 4),
        }
    return out


def player_rows(player_games, rolling_games, min_avg_minutes):
    """Per-game player rows (with 'date') -> list of dicts shaped like the stats.nba.com path."""
    by_player, team_dates = {}, {}
    for r in player_games:
        by_player.setdefault((r["espn_id"], r["player"]), []).append(r)
        team_dates.setdefault(r["team"], set()).add(r["date"])
    out = []
    for (espn_id, name), games in by_player.items():
        games = sorted(games, key=lambda g: g["date"], reverse=True)[:rolling_games]
        total_min = sum(g["min"] for g in games)
        if not games or total_min <= 0 or total_min / len(games) < min_avg_minutes:
            continue
        last5 = games[:5]
        out.append({
            "espn_id": espn_id, "player_name": name, "team_abbr": games[0]["team"],
            # Minutes model (minutes.py); base_min_last5 is the old plain average, kept for comparison.
            "base_min": minutes.project_minutes(games, team_dates.get(games[0]["team"])),
            "base_min_last5": minutes.old_minutes(games),
            "ppm": round(sum(g["pts"] for g in games) / total_min, 4),
            "rpm": round(sum(g["reb"] for g in games) / total_min, 4),
            "apm": round(sum(g["ast"] for g in games) / total_min, 4),
            "last5_pts": [int(g["pts"]) for g in last5],
            "last5_reb": [int(g["reb"]) for g in last5],
            "last5_ast": [int(g["ast"]) for g in last5],
        })
    return out


def recent_team_games(slate_teams, today, per_team, fetch_day=ed.fetch_games, max_days=MAX_DAYS_BACK):
    """Newest completed games for each slate team, walking back from yesterday.

    Returns {event_id: game dict}; stops once every team has per_team games.
    """
    need = {t: per_team for t in slate_teams}
    chosen, day = {}, today - timedelta(days=1)
    for _ in range(max_days):
        if not any(v > 0 for v in need.values()):
            break
        try:
            games = fetch_day(day)
        except Exception as exc:  # noqa: BLE001 - one bad day should not stop the walk
            nc.warn(f"ESPN scoreboard for {day} failed ({exc}).")
            games = []
        for g in games:
            if not g.get("completed"):
                continue
            hit = False
            for t in (g["home"], g["away"]):
                if need.get(t, 0) > 0:
                    need[t] -= 1
                    hit = True
            if hit:
                chosen[g["event_id"]] = g
        day -= timedelta(days=1)
    return chosen


def fetch_summary(event_id):
    import requests

    r = requests.get(SUMMARY_URL, params={"event": event_id}, timeout=nc.ESPN_TIMEOUT)
    r.raise_for_status()
    return r.json()


def nba_player_ids():
    """{normalized name: nba_api player id} from nba_api's built-in list (no network)."""
    try:
        from nba_api.stats.static import players
        return {nc.norm_name(p["full_name"]): int(p["id"]) for p in players.get_players()}
    except Exception:  # noqa: BLE001
        return {}


ESPN_ID_OFFSET = 9_000_000_000  # ids for players nba_api's list doesn't know (rookies)


def _load_box_scores(games, fetch_event):
    """{event_id: game} -> (results, dated player rows, dated team rows)."""
    def load(item):
        eid, g = item
        try:
            return g, parse_box_score(fetch_event(eid))
        except Exception as exc:  # noqa: BLE001
            nc.warn(f"ESPN box score {eid} failed ({exc}).")
            return g, ([], [])

    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        results = list(pool.map(load, sorted(games.items())))

    p_games, t_games = [], []
    for g, (prows, trows) in results:
        for r in prows:
            p_games.append({**r, "date": g["date"]})
        for r in trows:
            t_games.append({**r, "date": g["date"]})
    return results, p_games, t_games


def fetch_player_data(slate_teams, today, team_id_map, rolling_games, min_avg_minutes,
                      fetch_day=ed.fetch_games, fetch_event=fetch_summary):
    """(team_metrics by nba team id, list of player dicts) from ESPN. Raises if nothing usable."""
    games = recent_team_games(slate_teams, today, rolling_games, fetch_day=fetch_day)
    if not games:
        raise RuntimeError("ESPN returned no recent games for today's teams")
    results, p_games, t_games = _load_box_scores(games, fetch_event)
    if not p_games:
        raise RuntimeError("ESPN box scores had no player rows")

    players = [p for p in player_rows(p_games, rolling_games, min_avg_minutes) if p["team_abbr"] in slate_teams]
    ids = nba_player_ids()
    for p in players:
        nba_id = ids.get(nc.norm_name(p["player_name"]))
        p["player_id"] = nba_id if nba_id else ESPN_ID_OFFSET + int(p["espn_id"] or 0)
        p["team_id"] = team_id_map.get(p["team_abbr"])
    metrics = {team_id_map[a]: m for a, m in team_metrics(t_games).items() if a in team_id_map}
    print(f"ESPN backup: {len(results)} box scores, {len(players)} players, defense/pace for {len(metrics)} teams.")
    return metrics, players


# ------------------------------------------------------- injury values ---

INJURY_TEAM_GAMES = 15  # team games read per team when valuing injured players


def injury_player_values(player_games, n=10):
    """Dated per-game player rows -> {team: {norm_name: (value, avg_min)}}.

    Same formula, window and minutes floor as nba_common.player_values (the
    stats.nba.com path that injury_scale was tuned on): per-game
    PTS + 0.7*AST + 0.5*REB over each player's own last n games, players
    averaging under MIN_VALUE_MINUTES skipped, team = most recent game's team.
    """
    by_player = {}
    for r in player_games:
        key = r.get("espn_id") or r["player"]
        by_player.setdefault(key, []).append(r)
    out = {}
    for games in by_player.values():
        games = sorted(games, key=lambda g: g["date"], reverse=True)[:n]
        avg_min = sum(g["min"] for g in games) / len(games)
        if avg_min < nc.MIN_VALUE_MINUTES:
            continue
        value = sum(g["pts"] + 0.7 * g["ast"] + 0.5 * g["reb"] for g in games) / len(games)
        out.setdefault(games[0]["team"], {})[nc.norm_name(games[0]["player"])] = (value, avg_min)
    return out


def fetch_injury_values(teams, today, per_team=INJURY_TEAM_GAMES,
                        fetch_day=ed.fetch_games, fetch_event=fetch_summary):
    """Injury values for `teams` from ESPN box scores. Raises if nothing usable.

    Only players who appeared in the team's last `per_team` games get a value,
    so someone out longer than that counts for nothing (the team's recent
    results already reflect that absence).
    """
    games = recent_team_games(set(teams), today, per_team, fetch_day=fetch_day)
    if not games:
        raise RuntimeError("ESPN returned no recent games for today's teams")
    results, p_games, _ = _load_box_scores(games, fetch_event)
    if not p_games:
        raise RuntimeError("ESPN box scores had no player rows")
    values = injury_player_values(p_games)
    values = {t: v for t, v in values.items() if t in teams}
    print(f"ESPN injury values: {len(results)} box scores, "
          f"{sum(len(v) for v in values.values())} players across {len(values)} teams.")
    return values
