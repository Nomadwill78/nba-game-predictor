"""Bet tracker: the daily paper slate, grading, and the summary the site shows.

Each day the tracker places two practice ("paper") bets from the model:
  * $10 on one game's moneyline: the side where the model's win chance beats
    the chance the book's price implies by the most (the biggest "edge").
  * $10 on a 3-player parlay built from the model's player milestone picks.
  * $10 each on a 4-, 5- and 6-player parlay from the same picks, one player
    per game, on days with enough games to fill them (BIG_PARLAY_LEGS).

Game bets use the real moneyline ESPN shows (DraftKings). A player leg uses
the book's real price when the pick carries one (book_odds); otherwise its
price is an estimate: priced as if the book charged about a 9% cut on it,
which comes to roughly the 25% books keep on a 3-leg prop parlay (about 44% on
6 legs, since the cut compounds with each leg). Those bets are marked
odds_estimated. Parlays are only placed when they pass the value rule (see
MIN_PARLAY_EDGE and value_parlays).

Everything here is pure (no network) so it can be tested offline. The scripts
scripts/paper_bets.py and scripts/grade_bets.py do the fetching and saving.
"""
import math
from statistics import NormalDist
from datetime import date, datetime, timezone

import price_log

DEFAULT_STAKE = 10.0
PARLAY_LEGS = 3
# Bigger practice parlays, tracked separately so their results can be compared
# with the 3-player one. Strictly one player per game (same-game legs move
# together); a size that can't be filled is skipped that day.
BIG_PARLAY_LEGS = (4, 5, 6)
# 0.9086 ** 3 is about 0.75: a book keeping ~25% of a 3-leg prop parlay.
PARLAY_LEG_FACTOR = 0.9086
MIN_LEG_DECIMAL = 1.05          # books rarely pay less than about -2000 on a leg
MARGIN_STDEV = 14.0             # same win-probability curve as fetch_nba_games.py
EDGE_GOAL = 0.05                # "beat the book by 5 points" before real money
MIN_BETS_FOR_READ = 30          # about 4 to 6 weeks of one game bet a day
BETS_FOR_CONFIDENCE = 100
SKIP_INJURY = ("out", "doubtful", "questionable", "day-to-day")
CAL_BUCKETS = [(0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.01)]
MAX_BETS_IN_EXPORT = 300
CLV_GOAL = 0.015                # plan's go/no-go: average CLV of +1.5% or better
CLV_BETS_FOR_READ = 250         # ... over at least 250 paper bets
CLV_LOOKBACK_DAYS = 14          # stop looking for a close this long after the bet
VOID_AFTER_DAYS = 4             # a leg still ungraded this long after (postponed game) is voided
# Skip rule: no game bet on a game where the model's own margin (before it is
# anchored to the line) and the book's margin are more than this many points apart. The model doesn't factor
# injuries yet, so a gap that big usually means stars are sitting (Dec 27: model
# HOU by 6.2, book HOU by 17.5, which made OKC +800 the "best edge"). Keep it
# until the injury / minutes upgrade is built. None turns the rule off.
MAX_MODEL_BOOK_GAP = 6.0


# ------------------------------------------------------------------ odds ---

def win_prob(home_margin):
    """Home team's chance to win from the projected home margin."""
    return 0.5 * (1.0 + math.erf(float(home_margin) / (MARGIN_STDEV * math.sqrt(2))))


def american_to_decimal(odds):
    odds = int(odds)
    return 1.0 + (odds / 100.0 if odds > 0 else 100.0 / -odds)


def decimal_to_american(dec):
    if dec is None or dec <= 1.0:
        return None
    return int(round((dec - 1.0) * 100)) if dec >= 2.0 else int(round(-100.0 / (dec - 1.0)))


def implied_prob(odds):
    """Chance the book's price implies (its cut included)."""
    return 1.0 / american_to_decimal(odds)


def fmt_odds(odds):
    return "-" if odds is None else (f"+{odds}" if odds > 0 else str(odds))


def _r(x, n=4):
    return None if x is None else round(float(x), n)


# ----------------------------------------------------------- the slate ---

def matchup_key(away, home):
    return f"{away}@{home}"


def market_home_margin(g):
    """The book's home margin: the spread (market_margin) if ESPN gave one,
    else the margin its no-vig moneyline implies on the model's own curve.
    None if neither is there."""
    if g.get("market_margin") is not None:
        return float(g["market_margin"])
    if g.get("home_ml") is None or g.get("away_ml") is None:
        return None
    ph, pa = implied_prob(g["home_ml"]), implied_prob(g["away_ml"])
    p = min(max(ph / (ph + pa), 1e-6), 1 - 1e-6)
    return MARGIN_STDEV * NormalDist().inv_cdf(p)


def model_book_gap(g):
    """Points between the model's own home margin and the book's, or None.

    Uses model_margin (the model before it is anchored to the line) when the
    row has it: the anchored proj_margin always sits close to the book, so it
    would hide exactly the disagreement the skip rule looks for."""
    market = market_home_margin(g)
    model = g.get("model_margin", g.get("proj_margin"))
    if market is None or model is None:
        return None
    return abs(float(model) - market)


def _too_far_apart(gap, max_gap):
    # A game we can't check (no spread, no moneyline) has nothing to bet anyway.
    return max_gap is not None and (gap is None or round(gap, 2) > max_gap)


def gap_skips(games, started=frozenset(), max_gap=MAX_MODEL_BOOK_GAP):
    """Unstarted games the skip rule keeps out of today's game bet: [{matchup, gap}]."""
    out = []
    for g in games:
        if (g.get("home"), g.get("away")) in started or g.get("proj_margin") is None:
            continue
        if g.get("home_ml") is None and g.get("away_ml") is None:
            continue  # nothing to bet on this game anyway
        gap = model_book_gap(g)
        if _too_far_apart(gap, max_gap):
            out.append({"matchup": f"{g.get('away')} @ {g.get('home')}", "gap": _r(gap, 1)})
    return out


def choose_game_bet(games, started=frozenset(), stake=DEFAULT_STAKE, max_gap=MAX_MODEL_BOOK_GAP):
    """The game bet for the day, or None if no unstarted game qualifies.

    games: rows of games_today.json (away, home, proj_margin, market_margin, home_ml, away_ml).
    started: {(home, away)} for games already under way; those are skipped.
    max_gap: games where the model and the book are more than this many points
    apart are skipped (see MAX_MODEL_BOOK_GAP); None turns the rule off.
    """
    best = None
    for g in games:
        home, away = g.get("home"), g.get("away")
        if (home, away) in started or g.get("proj_margin") is None:
            continue
        gap = model_book_gap(g)
        if _too_far_apart(gap, max_gap):
            continue
        p_home = win_prob(g["proj_margin"])
        for team, opp, p, ml in ((home, away, p_home, g.get("home_ml")), (away, home, 1 - p_home, g.get("away_ml"))):
            if ml is None:
                continue
            ml = int(ml)
            book = implied_prob(ml)
            cand = {"team": team, "opp": opp, "home": home, "away": away, "p": p, "ml": ml, "book": book,
                    "edge": p - book, "gap": gap}
            if best is None or (cand["edge"], cand["p"]) > (best["edge"], best["p"]):
                best = cand
    if best is None:
        return None
    dec = american_to_decimal(best["ml"])
    leg = {
        "kind": "game", "matchup": f"{best['away']} @ {best['home']}", "away": best["away"], "home": best["home"],
        "pick": best["team"], "label": f"{best['team']} to beat {best['opp']}",
        "model_prob": _r(best["p"]), "book_odds": best["ml"], "book_prob": _r(best["book"]), "decimal": _r(dec),
        "model_book_gap": _r(best["gap"], 1),
    }
    return {
        "kind": "game", "stake": stake, "label": f"{best['team']} to win ({fmt_odds(best['ml'])})", "legs": [leg],
        "model_prob": _r(best["p"]), "book_odds": best["ml"], "book_prob": _r(best["book"]),
        "decimal_odds": _r(dec), "odds_estimated": False, "edge": _r(best["edge"]),
    }


def _leg_decimal(p):
    return max(MIN_LEG_DECIMAL, PARLAY_LEG_FACTOR / p)


def _leg_price(x, p):
    """(decimal odds, estimated?) for one leg: the book's real price when the
    pick carries one (book_odds, American), else the estimate."""
    if x.get("book_odds") is not None:
        return american_to_decimal(x["book_odds"]), False
    return _leg_decimal(p), True


# Value rule: a practice parlay is placed only when the model's chance of the
# whole parlay beats the chance the book's price implies (its cut included) by
# more than MIN_PARLAY_EDGE. Every parlay before this rule was placed with the
# model below the book (Dec 26: 70.9% vs 86.4%). An estimated price is built
# from the model's own chance plus the book's usual cut, so it can never show
# value: until real prop prices come in, parlays are skipped and the reason logged.
MIN_PARLAY_EDGE = 0.0


def value_skip_reason(bet, min_edge=MIN_PARLAY_EDGE):
    """None if the parlay has value, else a plain reason it was skipped."""
    if bet is None:
        return None
    if bet.get("odds_estimated"):
        return ("no real book price for every leg, so value can't be measured "
                f"(estimated: model {bet['model_prob']:.0%} vs book {bet['book_prob']:.0%})")
    if bet.get("edge") is None or bet["edge"] <= min_edge:
        return f"no value: model {bet['model_prob']:.0%} vs book {bet['book_prob']:.0%}"
    return None


def value_parlays(prop_picks, projections, started=frozenset(), stake=DEFAULT_STAKE, min_edge=MIN_PARLAY_EDGE):
    """The day's practice parlays that pass the value rule: (bets, skipped).

    Builds the 3-player parlay and the 4/5/6-player ones from legs the book
    prices below the model's chance (leg value), then keeps a parlay only if
    the whole thing still beats the book. skipped: [{name, legs, reason}].
    """
    pool = [t for t in _eligible_pool(prop_picks, projections, started) if t[3] > 0]
    bets, skipped = [], []
    sizes = [("parlay", PARLAY_LEGS, False)] + [(f"parlay{n}", n, True) for n in BIG_PARLAY_LEGS]
    full = _eligible_pool(prop_picks, projections, started)
    for name, n, one_per_game in sizes:
        bet = _parlay_from_pool(pool, stake, n, one_per_game)
        if bet is None:
            # Say why: too few picks at all, or too few with value.
            probe = _parlay_from_pool(full, stake, n, one_per_game)
            reason = (value_skip_reason(probe, min_edge) or "too few legs with value") if probe else \
                f"not enough player picks for {n} legs"
            skipped.append({"name": name, "legs": n, "reason": reason})
            continue
        reason = value_skip_reason(bet, min_edge)
        if reason:
            skipped.append({"name": name, "legs": n, "reason": reason})
            continue
        bets.append({**bet, "slate_name": None if name == "parlay" else name})
    return bets, skipped


def choose_parlay(prop_picks, projections, started=frozenset(), stake=DEFAULT_STAKE, legs=PARLAY_LEGS,
                  one_per_game=False):
    """A parlay of `legs` different players, or None if there aren't enough.

    prop_picks: output of picks.js propPicks (one best milestone per player,
    strongest first). projections: rows of player_projections.json, used for
    player ids and injury tags. Players tagged out/doubtful/questionable/
    day-to-day and games already started are skipped. Legs come from different
    games where possible, then from different teams; with one_per_game=True
    they only ever come from different games.
    """
    pool = _eligible_pool(prop_picks, projections, started)
    return _parlay_from_pool(pool, stake, legs, one_per_game)


def _eligible_pool(prop_picks, projections, started):
    rows = {(r.get("player"), r.get("team")): r for r in projections or []}
    started_keys = {matchup_key(a, h) for h, a in started}
    pool = []
    for x in prop_picks or []:
        row = rows.get((x.get("player"), x.get("team")))
        if row is None or row.get("player_id") is None:
            continue
        if x.get("gameKey") in started_keys:
            continue
        status = str(row.get("inj_status") or "").strip().lower()
        if any(status.startswith(s) for s in SKIP_INJURY):
            continue
        p = float(x["prob"])
        if not 0 < p < 1:
            continue
        dec, _ = _leg_price(x, p)
        pool.append((x, row, p, p - 1.0 / dec))  # last: the leg's edge over the book
    pool.sort(key=lambda t: -t[2])
    return pool


def _parlay_from_pool(pool, stake, legs, one_per_game):
    chosen, games_used, teams_used = [], set(), set()
    for x, row, p, _ in pool:  # first pass: one leg per game
        if len(chosen) < legs and x["gameKey"] not in games_used:
            chosen.append((x, row, p))
            games_used.add(x["gameKey"])
            teams_used.add(x["team"])
    for x, row, p, _ in pool:  # second pass: one leg per team
        if one_per_game:
            break
        if len(chosen) < legs and (x, row, p) not in chosen and x["team"] not in teams_used:
            chosen.append((x, row, p))
            teams_used.add(x["team"])
    if len(chosen) < legs:
        return None

    out_legs, prob, dec, estimated = [], 1.0, 1.0, False
    for x, row, p in chosen:
        d, est = _leg_price(x, p)
        estimated = estimated or est
        prob *= p
        dec *= d
        leg = {
            "kind": "prop", "matchup": x.get("matchup"), "player": x["player"], "player_id": int(row["player_id"]),
            "team": x["team"], "stat": x["stat"], "milestone": int(x["milestone"]),
            "label": f"{x['player']} {int(x['milestone'])}+ {x['stat']}",
            "model_prob": _r(p), "decimal": _r(d), "odds_estimated": est,
        }
        if not est:
            leg["book_odds"] = int(x["book_odds"])
            leg["book_prob"] = _r(1.0 / d)
        out_legs.append(leg)
    book_odds = decimal_to_american(dec)
    return {
        "kind": "parlay", "stake": stake,
        "label": f"{legs}-player parlay ({fmt_odds(book_odds)}{' est.' if estimated else ''})", "legs": out_legs,
        "model_prob": _r(prob), "book_odds": book_odds, "book_prob": _r(1.0 / dec),
        "decimal_odds": _r(dec), "odds_estimated": estimated,
        "edge": None if estimated else _r(prob - 1.0 / dec),
    }


def choose_big_parlays(prop_picks, projections, started=frozenset(), stake=DEFAULT_STAKE, sizes=BIG_PARLAY_LEGS):
    """The day's bigger practice parlays: (bets, skipped).

    bets: one parlay per size that can be filled with one player per game, each
    tagged with slate_name 'parlay4' / 'parlay5' / 'parlay6' so it gets its own
    slate key. skipped: [{legs, games}] for sizes with too few games that have a
    qualifying player pick (games = how many did).
    """
    pool = _eligible_pool(prop_picks, projections, started)
    games = len({t[0]["gameKey"] for t in pool})
    bets, skipped = [], []
    for n in sizes:
        bet = _parlay_from_pool(pool, stake, n, one_per_game=True)
        if bet is None:
            skipped.append({"legs": n, "games": games})
        else:
            bets.append({**bet, "slate_name": f"parlay{n}"})
    return bets, skipped


def slate_key(bet_date, bet):
    """nba_bets.slate_key for an auto paper bet ('YYYY-MM-DD:paper:game', ':paper:parlay', ':paper:parlay4' ...)."""
    return f"{bet_date}:paper:{bet.get('slate_name') or bet['kind']}"


def legs_started(legs, started):
    """True if any leg's game is under way (then the bet is locked)."""
    started_keys = {matchup_key(a, h) for h, a in started}
    for leg in legs or []:
        key = (leg.get("matchup") or "").replace(" ", "")
        if key in started_keys:
            return True
    return False


def to_row(bet, bet_date, slate_key, mode="paper", source="auto", now_iso=None):
    """Bet dict -> nba_bets row."""
    return {
        "bet_date": bet_date, "kind": bet["kind"], "mode": mode, "source": source, "slate_key": slate_key,
        "label": bet["label"], "stake": bet["stake"], "legs": bet["legs"], "model_prob": bet["model_prob"],
        "book_odds": bet["book_odds"], "book_prob": bet["book_prob"], "decimal_odds": bet["decimal_odds"],
        "odds_estimated": bet["odds_estimated"], "edge": bet["edge"], "status": "pending",
        "payout": None, "profit": None, "graded_at": None,
        "updated_at": now_iso or datetime.now(timezone.utc).isoformat(),
    }


# ------------------------------------------------------------- grading ---

def grade_leg(leg, finals, prop_actuals):
    """'won' | 'lost' | 'void' | 'pending' for one leg.

    finals: {(home, away): (home_pts, away_pts)} for finished games.
    prop_actuals: {(player_id, stat): actual or None}; present only once the
    projection is graded (None actual = did not play, so the leg is void).
    """
    if leg.get("kind") == "game":
        score = finals.get((leg["home"], leg["away"]))
        if score is None:
            return "pending"
        home_pts, away_pts = score
        if home_pts == away_pts:
            return "void"
        winner = leg["home"] if home_pts > away_pts else leg["away"]
        return "won" if winner == leg["pick"] else "lost"
    key = (int(leg["player_id"]), leg["stat"])
    if key not in prop_actuals:
        return "pending"
    actual = prop_actuals[key]
    if actual is None:
        return "void"
    return "won" if float(actual) >= float(leg["milestone"]) else "lost"


def grade_bet(bet, finals, prop_actuals, today=None, now_iso=None):
    """Updated fields for a bet row (legs with results, status, payout, profit).

    A lost leg loses the bet. A void leg drops out, as books do, and the bet
    pays on the legs left; all legs void returns the stake.
    """
    today = today or datetime.now(timezone.utc).date()
    bet_day = bet["bet_date"] if isinstance(bet["bet_date"], date) else date.fromisoformat(str(bet["bet_date"])[:10])
    stale = (today - bet_day).days >= VOID_AFTER_DAYS
    legs = []
    for leg in bet.get("legs") or []:
        result = grade_leg(leg, finals, prop_actuals)
        if result == "pending" and stale:
            result = "void"
        legs.append({**leg, "result": result})
    results = [l["result"] for l in legs]
    stake = float(bet["stake"])
    if "lost" in results:
        status, payout = "lost", 0.0
    elif "pending" in results or not results:
        status, payout = "pending", None
    else:
        won = [l for l in legs if l["result"] == "won"]
        if not won:
            status, payout = "void", stake
        else:
            dec = 1.0
            for l in won:
                dec *= float(l["decimal"])
            status, payout = "won", stake * dec
    out = {"legs": legs, "status": status}
    if status != "pending":
        out.update({"payout": round(payout, 2), "profit": round(payout - stake, 2),
                    "graded_at": now_iso or datetime.now(timezone.utc).isoformat()})
    return out


def clv_update(bet, snapshots):
    """Closing price and CLV for a game bet, as fields to save, or None.

    snapshots: nba_price_log rows for the bet's game date. Parlays have no
    real prices yet (Phase 2 adds them), so they are skipped.
    """
    if bet.get("kind") != "game" or bet.get("status") == "void" or not bet.get("legs"):
        return None
    leg = bet["legs"][0]
    close = price_log.closing_snapshot(snapshots, leg.get("home"), leg.get("away"))
    res = price_log.leg_clv(leg, close)
    if res is None:
        return None
    return {"legs": [{**leg, **res}] + list(bet["legs"][1:]),
            "close_odds": res["close_odds"], "close_prob": res["close_prob"], "clv": res["clv"]}


# ------------------------------------------------------------- summary ---

def _money(x):
    return round(float(x), 2)


def _record(bets):
    graded = [b for b in bets if b.get("status") in ("won", "lost")]
    staked = sum(float(b["stake"]) for b in graded)
    profit = sum(float(b.get("profit") or 0) for b in graded)
    return {
        "bets": len(bets),
        "won": sum(b.get("status") == "won" for b in bets),
        "lost": sum(b.get("status") == "lost" for b in bets),
        "void": sum(b.get("status") == "void" for b in bets),
        "pending": sum(b.get("status") == "pending" for b in bets),
        "staked": _money(staked),
        "profit": _money(profit),
        "roi": round(profit / staked, 4) if staked else None,
    }


def _mean(xs):
    xs = [float(x) for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


def _calibration(legs):
    out = []
    for lo, hi in CAL_BUCKETS:
        b = [l for l in legs if l.get("model_prob") is not None and lo <= float(l["model_prob"]) < hi]
        hits = sum(l["result"] == "won" for l in b)
        out.append({
            "range": f"{int(lo * 100)}-{min(100, int(hi * 100))}%", "n": len(b),
            "model_avg": _mean(l["model_prob"] for l in b), "hit_rate": round(hits / len(b), 4) if b else None,
        })
    return out


def _verdict(game_bets):
    graded = [b for b in game_bets if b.get("status") in ("won", "lost")]
    n = len(graded)
    if n < MIN_BETS_FOR_READ:
        return {"level": "early", "text": f"Too early to tell: {n} of {MIN_BETS_FOR_READ} game bets graded. Keep betting on paper."}
    win_rate = sum(b["status"] == "won" for b in graded) / n
    book = _mean(b.get("book_prob") for b in graded) or 0
    gap = (win_rate - book) * 100
    profit = sum(float(b.get("profit") or 0) for b in graded)
    sure = "" if n >= BETS_FOR_CONFIDENCE else f" Keep going to {BETS_FOR_CONFIDENCE} bets to be sure."
    if gap >= EDGE_GOAL * 100 and profit > 0:
        return {"level": "beating", "text": f"Game picks won {win_rate:.0%} of the time; the book's prices expected {book:.0%}. "
                f"That's the {int(EDGE_GOAL * 100)}-point gap we want.{sure}"}
    if gap > 0:
        return {"level": "close", "text": f"Ahead of the book by {gap:.1f} points, short of the {int(EDGE_GOAL * 100)}-point goal. Stay on paper."}
    return {"level": "behind", "text": f"Behind the book by {abs(gap):.1f} points. Stay on paper."}


def _by_size(parlays):
    """Parlay records split by how many legs were placed: [{legs, ...record}], smallest first."""
    sizes = {}
    for b in parlays:
        sizes.setdefault(len(b.get("legs") or []), []).append(b)
    return [{"legs": n, **_record(sizes[n])} for n in sorted(sizes) if n > 0]


def mode_summary(bets):
    """Totals, per-kind records, model vs book, calibration and daily running profit."""
    game = [b for b in bets if b.get("kind") == "game"]
    parlay = [b for b in bets if b.get("kind") == "parlay"]
    graded_game = [b for b in game if b.get("status") in ("won", "lost")]
    goal = [b for b in game if b.get("edge") is not None and float(b["edge"]) >= EDGE_GOAL]
    legs = [l for b in bets for l in (b.get("legs") or []) if l.get("result") in ("won", "lost")]

    by_day = {}
    for b in bets:
        d = str(b["bet_date"])[:10]
        day = by_day.setdefault(d, {"date": d, "staked": 0.0, "profit": 0.0, "pending": 0})
        if b.get("status") in ("won", "lost"):
            day["staked"] += float(b["stake"])
            day["profit"] += float(b.get("profit") or 0)
        elif b.get("status") == "pending":
            day["pending"] += 1
    running, daily = 0.0, []
    for d in sorted(by_day):
        running += by_day[d]["profit"]
        daily.append({**by_day[d], "staked": _money(by_day[d]["staked"]), "profit": _money(by_day[d]["profit"]),
                      "running": _money(running)})

    return {
        "totals": _record(bets),
        "game": _record(game),
        "parlay": _record(parlay),
        "parlay_by_size": _by_size(parlay),
        "game_vs_book": {
            "n": len(graded_game),
            "win_rate": round(sum(b["status"] == "won" for b in graded_game) / len(graded_game), 4) if graded_game else None,
            "book_expected": _mean(b.get("book_prob") for b in graded_game),
            "model_expected": _mean(b.get("model_prob") for b in graded_game),
            "avg_edge": _mean(b.get("edge") for b in game),
            "edge_goal": EDGE_GOAL,
            "goal_bets": _record(goal),
        },
        "calibration": {
            "game": _calibration([l for l in legs if l.get("kind") == "game"]),
            "player": _calibration([l for l in legs if l.get("kind") == "prop"]),
        },
        "daily": daily,
        "clv": price_log.summarize_clv(bets),
        "verdict": _verdict(game),
    }


def _public_bet(b):
    keep = ("id", "bet_date", "kind", "mode", "source", "label", "stake", "legs", "model_prob", "book_odds",
            "book_prob", "decimal_odds", "odds_estimated", "edge", "status", "payout", "profit",
            "close_odds", "close_prob", "clv")
    return {k: b.get(k) for k in keep}


def build_history(bets, now=None):
    """All nba_bets rows -> the bet_history.json document the site reads."""
    now = now or datetime.now(timezone.utc)
    bets = sorted(bets, key=lambda b: (str(b["bet_date"]), b.get("kind") != "game", b.get("id") or 0), reverse=True)
    paper = [b for b in bets if b.get("mode", "paper") == "paper"]
    real = [b for b in bets if b.get("mode") == "real"]
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "settings": {"stake": DEFAULT_STAKE, "parlay_legs": PARLAY_LEGS, "edge_goal": EDGE_GOAL,
                     "min_bets_for_read": MIN_BETS_FOR_READ,
                     "clv_goal": CLV_GOAL, "clv_bets_for_read": CLV_BETS_FOR_READ, "parlay_book_cut": round(1 - PARLAY_LEG_FACTOR ** PARLAY_LEGS, 3),
                     "parlay_sizes": [PARLAY_LEGS, *BIG_PARLAY_LEGS],
                     "parlay_book_cut_max": round(1 - PARLAY_LEG_FACTOR ** max(PARLAY_LEGS, *BIG_PARLAY_LEGS), 3)},
        "paper": mode_summary(paper),
        "real": mode_summary(real) if real else None,
        "bets": [_public_bet(b) for b in bets[:MAX_BETS_IN_EXPORT]],
    }

