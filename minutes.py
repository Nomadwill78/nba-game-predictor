"""Minutes projections for player props.

Every player stat projection is minutes x per-minute rate, so a minutes miss
moves points, rebounds and assists together. The old projection was the plain
average of the player's last five games. Graded projections ran high on all
three stats (Dec 25-28: PTS -1.13, REB -0.36, AST -0.33 actual minus
projection), which points at minutes. The replay in
scripts/benchmark_minutes.py found the biggest cause in the injury minutes
boost (fetch_player_props.MINUTES_REDISTRIBUTED), now cut from 0.7 to 0.06.

This projection:
  * weights recent games more (half-life HALF_LIFE games) over the last WINDOW
    games the player played,
  * leaves out short games that look like an early exit (an injury, ejection
    or foul trouble), under SHORT_GAME_SHARE of the player's typical minutes,
  * trims a player who just came back from missing team games, since coaches
    usually limit minutes at first (RETURN_FACTOR), and
  * scales the result by CALIBRATION, fit by scripts/benchmark_minutes.py so
    projected minutes are not too high or low on average.

Pure functions only; scripts/benchmark_minutes.py replays it on past games.
"""
WINDOW = 10
HALF_LIFE = 4.0
SHORT_GAME_SHARE = 0.5
RETURN_FACTOR = 0.9
CALIBRATION = 1.0


def old_minutes(games):
    """The previous projection: plain average of the last five games played (newest first)."""
    last5 = [g["min"] for g in games[:5]]
    return round(sum(last5) / len(last5), 1) if last5 else None


def missed_recent(games, team_dates, look=3, current_team=None):
    """How many of the team's last `look` games the player sat out.

    games: the player's games, newest first, each with 'date'. team_dates: the
    team's game dates before the projected game (any order). Only games for
    current_team (default: the newest game's team) count as played, so an
    old-team game on the same date cannot hide a missed one after a trade.
    """
    if current_team is None and games:
        current_team = games[0].get("team")
    played = {g["date"] for g in games if g.get("team") == current_team}
    recent = sorted(team_dates, reverse=True)[:look]
    return sum(d not in played for d in recent)


def project_minutes(games, team_dates=None, calibration=CALIBRATION, current_team=None):
    """Projected minutes from a player's recent games (newest first, each with 'min', 'date' and 'team')."""
    if current_team is None and games:
        current_team = games[0].get("team")  # before zero-minute rows are dropped
    games = [g for g in games if g.get("min") is not None and g["min"] > 0][:WINDOW]
    if not games:
        return None
    mins = sorted(g["min"] for g in games)
    typical = mins[len(mins) // 2]
    kept = [g for g in games if g["min"] >= SHORT_GAME_SHARE * typical] or games
    w = [0.5 ** (i / HALF_LIFE) for i in range(len(kept))]
    proj = sum(wi * g["min"] for wi, g in zip(w, kept)) / sum(w)
    if team_dates and missed_recent(games, team_dates, current_team=current_team) >= 2:
        proj *= RETURN_FACTOR
    return round(proj * calibration, 1)


def fit_calibration(pairs):
    """Least-squares multiplier c so that actual ~= c x projected. pairs: (projected, actual)."""
    num = sum(p * a for p, a in pairs if p and a is not None)
    den = sum(p * p for p, a in pairs if p and a is not None)
    return round(num / den, 3) if den else None
