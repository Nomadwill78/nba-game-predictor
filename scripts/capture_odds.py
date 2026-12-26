"""Save today's pre-game odds from ESPN into nba_price_log, and mark closing prices.

Each run:
  1. saves the price of every game ESPN still shows as not started, labelled
     'open' (first price seen for that game) or 'snapshot';
  2. for every game ESPN now shows as started, labels its latest saved price
     'close' and records when the start was first seen.
So the close is the last price saved before the game actually tipped, even
when it tips late.

Started every 10 minutes by a Cloudflare Worker (cloudflare/capture-timer),
with GitHub's own schedule in capture-odds.yml as a backup, and once in each
pre-tipoff run.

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
    cfg = nc.supabase_config()
    if cfg is None:
        rows, _ = price_log.plan_capture(payload, [], now.isoformat())
        print(f"Dry run: {len(rows)} price snapshot(s) for {day} (no database configured); "
              f"{len(price_log.started_event_ids(payload))} game(s) already started.")
        for r in rows:
            print(f"  {r['away']}@{r['home']} {r['home_ml']}/{r['away_ml']} spread {r['home_spread']} "
                  f"({r['minutes_to_tip']:.0f} min to listed start)")
        return 0
    try:
        existing = nc.sb_get_all(cfg, "nba_price_log", select="id,event_id,captured_at,snapshot_type",
                                 game_date=f"eq.{day}")
    except Exception as exc:  # noqa: BLE001
        nc.warn(f"could not read saved prices for {day} ({exc}); nothing saved.")
        return 0
    rows, closes = price_log.plan_capture(payload, existing, now.isoformat())
    saved = marked = 0
    if rows:
        try:
            nc.sb_upsert(cfg, "nba_price_log", rows, "event_id,captured_at")
            saved = len(rows)
        except Exception as exc:  # noqa: BLE001
            nc.warn(f"could not save price snapshots ({exc}).")
    for c in closes:
        try:
            nc.sb_patch(cfg, "nba_price_log", {"id": c["id"]},
                        {"snapshot_type": "close", "start_seen_at": c["start_seen_at"]})
            marked += 1
        except Exception as exc:  # noqa: BLE001
            nc.warn(f"could not mark a closing price ({exc}).")
    print(f"{day}: saved {saved} price snapshot(s), marked {marked} closing price(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
