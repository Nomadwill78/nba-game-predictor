"""Place today's paper bets: $10 on one game, $10 on a 3-player parlay, and
$10 each on a 4-, 5- and 6-player parlay when the slate has enough games.
A parlay goes in only when the model's chance beats the book's price
(bet_tracker.value_parlays); otherwise it is skipped and the reason printed.

Runs after the projections are built (run_1hr_before_tipoff.py). Reads
games_today.json and player_projections.json, picks the bets (see
bet_tracker.py), saves them to the nba_bets table and rewrites
bet_history.json for the site's Bet Tracker tab.

The fetcher runs every two hours, so the slate is refreshed each run with the
latest odds and projections until the first of its games tips off. After that
the bet is locked and never changes.

The repo, its job logs and the site are public, but the tracker is private:
the data is written only as bet_history.enc.json, encrypted with the
TRACKER_PASSWORD secret (scripts/encrypt_bets.js), and the bets themselves
are printed only on a dry run.

With no database (SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY unset), or when it
can't tell which games have started, it only prints the slate (dry run).
"""
import json
import os
import shutil
import subprocess
import sys
from datetime import date

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import bet_tracker as bt  # noqa: E402
import espn_data  # noqa: E402
import nba_common as nc  # noqa: E402

GAMES_FILE = os.path.join(ROOT, "games_today.json")
PROPS_FILE = os.path.join(ROOT, "player_projections.json")
HISTORY_FILE = os.path.join(ROOT, "bet_history.enc.json")
BRIDGE = os.path.join(ROOT, "scripts", "prop_picks.js")
ENCRYPT = os.path.join(ROOT, "scripts", "encrypt_bets.js")


def _load(path, default):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def prop_picks(players, active):
    """picks.js propPicks via node; [] if node isn't available."""
    node = shutil.which("node")
    if not node:
        nc.warn("node not found; no parlay today.")
        return []
    try:
        out = subprocess.run([node, BRIDGE], input=json.dumps({"players": players, "active": sorted(active)}),
                             capture_output=True, text=True, timeout=60, check=True)
        return json.loads(out.stdout or "[]")
    except Exception as exc:  # noqa: BLE001
        nc.warn(f"could not build prop picks ({exc}); no parlay today.")
        return []


def export_history(cfg):
    """Rewrite the encrypted bet_history.enc.json for the private tracker page."""
    password = os.environ.get("TRACKER_PASSWORD", "")
    node = shutil.which("node")
    if not password or not node:
        nc.warn("TRACKER_PASSWORD secret or node missing; the private tracker page was not updated.")
        return
    rows = nc.sb_get_all(cfg, "nba_bets", select="*", order="bet_date.desc,id.desc")
    plain = json.dumps(bt.build_history(rows), default=str)
    out = subprocess.run([node, ENCRYPT, HISTORY_FILE], input=plain, capture_output=True, text=True,
                         timeout=120, env={**os.environ, "TRACKER_PASSWORD": password})
    if out.returncode != 0:
        nc.warn(f"could not encrypt the tracker data ({out.stderr.strip()}).")
    else:
        print(f"Private tracker data {out.stdout.strip()} ({len(rows)} bets).")


def describe(bet):
    if bet is None:
        return "  (none)"
    lines = [f"  {bet['label']}  stake ${bet['stake']:.0f}  model {bet['model_prob']:.0%}  "
             f"book {bet['book_prob']:.0%}{' (estimated)' if bet['odds_estimated'] else ''}"
             + ("" if bet["edge"] is None else f"  edge {bet['edge'] * 100:+.1f} pts")]
    for leg in bet["legs"]:
        lines.append(f"    - {leg['label']} ({leg['matchup']})  {leg['model_prob']:.0%}")
    return "\n".join(lines)


def main():
    games = _load(GAMES_FILE, [])
    proj = _load(PROPS_FILE, {})
    if not isinstance(games, list) or not games:
        print("No games today; no paper bets.")
        return 0
    bet_date = str(games[0].get("date"))
    try:
        started = espn_data.started_matchups(espn_data.fetch_games(date.fromisoformat(bet_date)))
    except Exception as exc:  # noqa: BLE001
        nc.warn(f"could not check which games have started ({exc}); printing the slate without saving.")
        started = None

    active = {bt.matchup_key(g["away"], g["home"]) for g in games}
    players = (proj or {}).get("projections") or []
    game_bet = bt.choose_game_bet(games, started or set())
    gap_skips = bt.gap_skips(games, started or set())
    if gap_skips:
        print(f"Skip rule: {len(gap_skips)} game(s) left out of the game bet because the model and the book "
              f"are more than {bt.MAX_MODEL_BOOK_GAP:g} points apart.")
    if game_bet is None and gap_skips:
        print("No game bet today: every unstarted game with a moneyline was too far from the book's line.")
    # Value rule (bet_tracker.MIN_PARLAY_EDGE): a parlay goes in only when the
    # model's chance beats the book's. The reason for each skip is logged.
    parlays, parlay_skips = bt.value_parlays(prop_picks(players, active), players, started or set())
    for skip in parlay_skips:
        print(f"No {skip['legs']}-player practice parlay today: {skip['reason']}.")
    cfg = nc.supabase_config()
    if cfg is None or started is None:
        # Dry run (preview job): show the slate. Scheduled runs keep it out of the public log.
        print(f"Paper slate for {bet_date}:\n GAME BET\n{describe(game_bet)}")
        for skip in gap_skips:
            print(f"  skipped {skip['matchup']}: model and book {skip['gap']:g} pts apart")
        if game_bet is None and not gap_skips:
            print(" (No game bet: no unstarted game has a moneyline from ESPN.)")
        for bet in parlays:
            print(f" {len(bet['legs'])}-PICK PARLAY\n{describe(bet)}")
        print("Not saved (no database configured or start times unknown).")
        return 0

    existing = {r["slate_key"]: r for r in nc.sb_get(cfg, "nba_bets", select="slate_key,legs",
                                                       bet_date=f"eq.{bet_date}", source="eq.auto")}
    rows = []
    for bet in (game_bet, *parlays):
        if bet is None:
            continue
        key = bt.slate_key(bet_date, bet)
        old = existing.get(key)
        if old is not None and bt.legs_started(old.get("legs"), started):
            print(f"The {bet['kind']} bet is locked (a game in it has started).")
            continue
        rows.append(bt.to_row(bet, bet_date, key))
    if rows:
        nc.sb_upsert(cfg, "nba_bets", rows, "slate_key")
        print(f"Saved {len(rows)} paper bet(s).")
    export_history(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
