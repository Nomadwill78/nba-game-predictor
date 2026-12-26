"""Price log: game odds snapshots, the closing line, and closing line value (CLV).

Phase 1 of the upgrade plan. Before a game starts, scripts/capture_odds.py
saves the price ESPN shows (DraftKings) every 15 minutes or so into the
nba_price_log table. The last snapshot taken before tip-off is treated as the
closing line: the price with the most information in it.

Closing line value says whether we got a better price than that close:

    clv = (decimal odds we got) x (no-vig closing chance) - 1

+0.03 means our bet would have been worth 3% more than its cost at the
closing price. Bettors who beat the close steadily tend to win over time, and
it settles in a few hundred bets, long before a win-loss record does.

Everything here is pure (no network) so it can be tested offline.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import nba_common as nc

EASTERN = ZoneInfo("America/New_York")
CLOSE_GOOD_MINUTES = 15   # the plan's target: close captured within 15 minutes of tip
CLOSE_OK_MINUTES = 60     # older than this, the "close" is too stale to grade CLV on


def _parse_time(value):
    """ISO time ('2026-12-25T17:00Z', with or without seconds) -> aware UTC datetime, or None."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _to_float(value):
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def parse_snapshot(scoreboard_json, captured_at):
    """ESPN scoreboard payload -> one price row per game that has not started.

    Row: event_id, game_date (US Eastern date of tip-off, the NBA's game date),
    tip_time, home, away, book, home_ml, away_ml, home_spread (expected home
    margin, e.g. 4.5 = home favored by 4.5), total, captured_at, minutes_to_tip.
    Games under way or over, and games with no odds, are left out.
    """
    captured = _parse_time(captured_at) or datetime.now(timezone.utc)
    rows = []
    for ev in scoreboard_json.get("events", []):
        try:
            comp = ev["competitions"][0]
            state = ((ev.get("status") or comp.get("status") or {}).get("type") or {}).get("state")
            if state in ("in", "post"):
                continue
            tip = _parse_time(ev.get("date") or comp.get("date"))
            if tip is None or tip <= captured:
                continue
            odds = comp.get("odds") or []
            if not odds:
                continue
            item = odds[0]
            teams = {c["homeAway"]: nc.norm_abbr(c["team"]["abbreviation"]) for c in comp["competitors"]}
            home, away = teams["home"], teams["away"]
            home_ml, away_ml = nc._side_moneyline(item, "home"), nc._side_moneyline(item, "away")
            spread = nc.parse_spread_details(item.get("details"), home, away)
            if home_ml is None and away_ml is None and spread is None:
                continue
            rows.append({
                "event_id": str(ev.get("id", "")),
                "game_date": tip.astimezone(EASTERN).date().isoformat(),
                "tip_time": tip.isoformat(),
                "home": home,
                "away": away,
                "book": str((item.get("provider") or {}).get("name") or "ESPN"),
                "home_ml": home_ml,
                "away_ml": away_ml,
                "home_spread": spread,
                "total": _to_float(item.get("overUnder")),
                "captured_at": captured.isoformat(),
                "minutes_to_tip": round((tip - captured).total_seconds() / 60.0, 1),
            })
        except (KeyError, IndexError, TypeError, AttributeError):
            continue
    return rows


# ------------------------------------------------------------------ odds ---

def decimal(odds):
    odds = int(odds)
    return 1.0 + (odds / 100.0 if odds > 0 else 100.0 / -odds)


def implied(odds):
    return 1.0 / decimal(odds)


def no_vig(home_ml, away_ml):
    """(home chance, away chance) with the book's cut taken out, or None without both prices."""
    if home_ml is None or away_ml is None:
        return None
    ph, pa = implied(home_ml), implied(away_ml)
    return ph / (ph + pa), pa / (ph + pa)


# ----------------------------------------------------------- the close ---

def closing_snapshot(snapshots, home, away, tip_time=None):
    """The last snapshot of (home, away) taken before tip-off, or None.

    snapshots: price rows for one game date (any games). tip_time defaults to
    the tip time stored on the rows. Rows without a moneyline are skipped.
    """
    best = None
    for s in snapshots or []:
        if s.get("home") != home or s.get("away") != away:
            continue
        if s.get("home_ml") is None or s.get("away_ml") is None:
            continue
        cap = _parse_time(s.get("captured_at"))
        tip = _parse_time(tip_time or s.get("tip_time"))
        if cap is None or tip is None or cap >= tip:
            continue
        if best is None or cap > best[0]:
            best = (cap, tip, s)
    if best is None:
        return None
    cap, tip, s = best
    return {**s, "minutes_before_tip": round((tip - cap).total_seconds() / 60.0, 1)}


def leg_clv(leg, close):
    """Closing price and CLV for a moneyline game leg, or None when it can't be graded.

    leg: a game leg from bet_tracker (home, away, pick, book_odds = price we got).
    close: closing_snapshot() for that game. A close older than an hour
    before tip is too stale to judge, so it returns None.
    """
    if close is None or leg.get("book_odds") is None:
        return None
    if close.get("minutes_before_tip") is None or close["minutes_before_tip"] > CLOSE_OK_MINUTES:
        return None
    fair = no_vig(close["home_ml"], close["away_ml"])
    if fair is None:
        return None
    is_home = leg.get("pick") == leg.get("home")
    close_odds = int(close["home_ml"] if is_home else close["away_ml"])
    fair_p = fair[0] if is_home else fair[1]
    got = int(leg["book_odds"])
    return {
        "close_odds": close_odds,
        "close_prob": round(fair_p, 4),
        "clv": round(decimal(got) * fair_p - 1.0, 4),
        "close_minutes_before_tip": close["minutes_before_tip"],
    }


def summarize_clv(bets):
    """CLV totals: how many bets have one, the average, the share that beat the close,
    how many graded game bets got a close at all, and how often it was captured
    within 15 minutes of tip (the plan's target is 95%)."""
    have = [b for b in bets if b.get("clv") is not None]
    graded_game = [b for b in bets if b.get("kind") == "game" and b.get("status") in ("won", "lost")]
    mins = [float(l["close_minutes_before_tip"]) for b in have for l in (b.get("legs") or [])
            if l.get("close_minutes_before_tip") is not None]
    n = len(have)
    return {
        "n": n,
        "avg_clv": round(sum(float(b["clv"]) for b in have) / n, 4) if n else None,
        "beat_close_rate": round(sum(float(b["clv"]) > 0 for b in have) / n, 4) if n else None,
        "coverage": round(sum(b.get("clv") is not None for b in graded_game) / len(graded_game), 4) if graded_game else None,
        "close_within_15": round(sum(m <= CLOSE_GOOD_MINUTES for m in mins) / len(mins), 4) if mins else None,
    }
