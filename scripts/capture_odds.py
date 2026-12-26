"""Save today's pre-game odds from ESPN into nba_price_log.

Runs every 15 minutes in the afternoon and evening (capture-odds.yml) and once
in each pre-tipoff run, so the last snapshot before each tip-off is close to
the real closing line. Only games that have not started are saved.

The job log is public; it prints counts only. Reads SUPABASE_URL and
SUPABASE_SERVICE_ROLE_KEY; with no database it prints what it would save.
"""
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import nba_common as nc  # noqa: E402
import price_log  # noqa: E402


def fetch_scoreboard(date_str):
    import requests

    r = requests.get(f"{nc.ESPN_BASE}/scoreboard", params={"dates": date_str.replace("-", "")},
                     timeout=nc.ESPN_TIMEOUT)
    r.raise_for_status()
    return r.json()


def main():
    now = datetime.now(timezone.utc)
    day = nc.game_day(now).date().isoformat()
    try:
        payload = fetch_scoreboard(day)
    except Exception as exc:  # noqa: BLE001
        nc.warn(f"could not fetch ESPN odds for {day} ({exc}); nothing saved.")
        return 0
    rows = price_log.parse_snapshot(payload, now.isoformat())
    if not rows:
        print(f"No upcoming games with odds for {day}.")
        return 0
    cfg = nc.supabase_config()
    if cfg is None:
        print(f"Dry run: {len(rows)} price snapshot(s) for {day} (no database configured).")
        for r in rows:
            print(f"  {r['away']}@{r['home']} {r['home_ml']}/{r['away_ml']} spread {r['home_spread']} "
                  f"({r['minutes_to_tip']:.0f} min to tip)")
        return 0
    try:
        nc.sb_upsert(cfg, "nba_price_log", rows, "event_id,captured_at")
    except Exception as exc:  # noqa: BLE001
        nc.warn(f"could not save price snapshots ({exc}).")
        return 0
    soonest = min(r["minutes_to_tip"] for r in rows)
    print(f"Saved {len(rows)} price snapshot(s) for {day}; next tip in {soonest:.0f} min.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
