"""Bet tracker: odds math, daily slate, grading, summary, the node bridge and the tab."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from tests import _path  # noqa: F401
import bet_tracker as bt
import nba_common as nc

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

GAMES = [
    # Model likes BBB by 6 (about 67%); book -150 implies 60%: edge about +7. Spread BBB -4 (2 pts apart).
    {"date": "2026-12-01", "away": "AAA", "home": "BBB", "proj_margin": 6.0, "market_margin": 4.0,
     "home_ml": -150, "away_ml": 130},
    # Model likes DDD by 1 (about 53%); book -300 implies 75%: CCC +250 (29%) vs model 47% is the bigger edge.
    # Spread DDD -6.5, so model and book are 5.5 pts apart: inside the skip rule.
    {"date": "2026-12-01", "away": "CCC", "home": "DDD", "proj_margin": 1.0, "market_margin": 6.5,
     "home_ml": -300, "away_ml": 250},
    {"date": "2026-12-01", "away": "EEE", "home": "FFF", "proj_margin": 3.0, "home_ml": None, "away_ml": None},
]
PROJ = [
    {"player": "P1", "team": "BBB", "player_id": 1, "matchup": "AAA @ BBB", "inj_status": ""},
    {"player": "P2", "team": "CCC", "player_id": 2, "matchup": "CCC @ DDD", "inj_status": ""},
    {"player": "P3", "team": "FFF", "player_id": 3, "matchup": "EEE @ FFF", "inj_status": ""},
    {"player": "P4", "team": "AAA", "player_id": 4, "matchup": "AAA @ BBB", "inj_status": "Questionable"},
    {"player": "P5", "team": "DDD", "player_id": 5, "matchup": "CCC @ DDD", "inj_status": ""},
]


def pick(player, team, game, stat, m, p):
    return {"player": player, "team": team, "gameKey": game, "matchup": game.replace("@", " @ "),
            "stat": stat, "milestone": m, "prob": p}


PICKS = [
    pick("P4", "AAA", "AAA@BBB", "PTS", 25, 0.90),  # questionable: skipped
    pick("P1", "BBB", "AAA@BBB", "PTS", 20, 0.85),
    pick("P5", "DDD", "CCC@DDD", "REB", 8, 0.80),
    pick("P2", "CCC", "CCC@DDD", "AST", 6, 0.75),
    pick("P3", "FFF", "EEE@FFF", "PTS", 15, 0.70),
    pick("Nobody", "ZZZ", "AAA@BBB", "PTS", 10, 0.95),  # not in projections: skipped
]


class OddsTests(unittest.TestCase):
    def test_conversions(self):
        self.assertAlmostEqual(bt.american_to_decimal(-150), 1 + 100 / 150)
        self.assertAlmostEqual(bt.american_to_decimal(130), 2.3)
        self.assertAlmostEqual(bt.implied_prob(-110), 110 / 210)
        self.assertEqual(bt.decimal_to_american(2.3), 130)
        self.assertEqual(bt.decimal_to_american(1.5), -200)
        self.assertIsNone(bt.decimal_to_american(1.0))
        self.assertAlmostEqual(bt.win_prob(0), 0.5)
        self.assertEqual(bt.fmt_odds(150), "+150")

    def test_parse_american(self):
        self.assertEqual(nc.parse_american("-150"), -150)
        self.assertEqual(nc.parse_american("+130"), 130)
        self.assertEqual(nc.parse_american(220), 220)
        self.assertEqual(nc.parse_american("EVEN"), 100)
        self.assertIsNone(nc.parse_american("OFF"))
        self.assertIsNone(nc.parse_american(50))
        self.assertIsNone(nc.parse_american(None))

    def test_parse_moneylines_both_espn_layouts(self):
        comp = lambda h, a, odds: {"competitions": [{"competitors": [  # noqa: E731
            {"homeAway": "home", "team": {"abbreviation": h}}, {"homeAway": "away", "team": {"abbreviation": a}}],
            "odds": odds}]}
        sb = {"events": [
            comp("NY", "WSH", [{"details": "NY -9.5", "homeTeamOdds": {"moneyLine": -450}, "awayTeamOdds": {"moneyLine": 350}}]),
            comp("GS", "DEN", [{"details": "DEN -4.5", "moneyline": {
                "home": {"open": {"odds": "+150"}, "close": {"odds": "+160"}},
                "away": {"close": {"odds": "-190"}}}}]),
            comp("BOS", "MIA", [{"details": "BOS -6.5"}]),  # no moneyline
            {"competitions": [{"competitors": [], "odds": []}]},  # malformed
        ]}
        self.assertEqual(nc.parse_moneylines(sb), {("NYK", "WAS"): (-450, 350), ("GSW", "DEN"): (160, -190)})


class SlateTests(unittest.TestCase):
    def test_game_bet_takes_biggest_edge(self):
        bet = bt.choose_game_bet(GAMES)
        self.assertEqual(bet["legs"][0]["pick"], "CCC")
        self.assertEqual(bet["book_odds"], 250)
        self.assertGreater(bet["edge"], 0.15)
        self.assertFalse(bet["odds_estimated"])
        self.assertEqual(bet["stake"], 10.0)

    def test_game_bet_skips_started_and_missing_odds(self):
        bet = bt.choose_game_bet(GAMES, started={("DDD", "CCC")})
        self.assertEqual(bet["legs"][0]["pick"], "BBB")
        self.assertIsNone(bt.choose_game_bet(GAMES, started={("DDD", "CCC"), ("BBB", "AAA")}))

    def test_game_bet_skips_big_model_book_gap(self):
        # The Dec 27 case: model HOU by 6.2, book HOU by 17.5 (11.3 apart), OKC +800 the "best edge".
        okc = {"away": "OKC", "home": "HOU", "proj_margin": 6.2, "market_margin": 17.5, "home_ml": -1320, "away_ml": 800}
        bet = bt.choose_game_bet([okc] + GAMES)
        self.assertEqual(bet["legs"][0]["pick"], "CCC")
        self.assertEqual(bet["legs"][0]["model_book_gap"], 5.5)
        # With the rule turned off, OKC wins on edge.
        self.assertEqual(bt.choose_game_bet([okc] + GAMES, max_gap=None)["legs"][0]["pick"], "OKC")

    def test_gap_uses_the_unanchored_model_margin(self):
        # The anchored pick sits near the book (gap 2.3), but the model itself is 11.3 away.
        okc = {"away": "OKC", "home": "HOU", "model_margin": 6.2, "proj_margin": 15.2, "market_margin": 17.5,
               "home_ml": -1320, "away_ml": 800}
        self.assertAlmostEqual(bt.model_book_gap(okc), 11.3)
        self.assertIsNone(bt.choose_game_bet([okc]))

    def test_gap_rule_boundary_is_more_than_six(self):
        g = {"away": "AAA", "home": "BBB", "proj_margin": 6.0, "market_margin": 0.0, "home_ml": 120, "away_ml": -140}
        self.assertEqual(bt.MAX_MODEL_BOOK_GAP, 6.0)
        self.assertIsNotNone(bt.choose_game_bet([g]))            # exactly 6 apart: allowed
        self.assertIsNone(bt.choose_game_bet([{**g, "proj_margin": 6.1}]))  # 6.1 apart: skipped

    def test_no_game_bet_when_every_game_is_too_far_apart(self):
        games = [{**g, "market_margin": (g["proj_margin"] or 0) + 10} for g in GAMES]
        self.assertIsNone(bt.choose_game_bet(games))
        skipped = bt.gap_skips(games)
        self.assertEqual([s["matchup"] for s in skipped], ["AAA @ BBB", "CCC @ DDD"])
        self.assertEqual(skipped[0]["gap"], 10.0)

    def test_gap_falls_back_to_moneyline_when_no_spread(self):
        # No spread: the book's margin comes from its no-vig moneyline on the same curve the model uses.
        g = {"away": "AAA", "home": "BBB", "proj_margin": 0.0, "home_ml": -150, "away_ml": 130}
        implied = bt.market_home_margin(g)
        self.assertAlmostEqual(implied, 2.8, delta=0.2)
        self.assertAlmostEqual(bt.model_book_gap(g), implied)
        self.assertIsNone(bt.model_book_gap({**g, "home_ml": None, "away_ml": None}))
        # Lopsided price with no spread still trips the rule.
        self.assertGreater(bt.model_book_gap({**g, "home_ml": -1320, "away_ml": 800}), 6.0)

    def test_gap_skips_ignores_started_games(self):
        games = [{**g, "market_margin": (g["proj_margin"] or 0) + 10} for g in GAMES]
        self.assertEqual([s["matchup"] for s in bt.gap_skips(games, started={("BBB", "AAA")})], ["CCC @ DDD"])

    def test_parlay_three_players_different_games(self):
        bet = bt.choose_parlay(PICKS, PROJ)
        names = [l["player"] for l in bet["legs"]]
        self.assertEqual(names, ["P1", "P5", "P3"])
        self.assertTrue(bet["odds_estimated"])
        self.assertIsNone(bet["edge"])
        self.assertAlmostEqual(bet["model_prob"], round(0.85 * 0.80 * 0.70, 4))
        # The estimated price keeps about 25% for the book.
        self.assertAlmostEqual(bet["model_prob"] * bet["decimal_odds"], 0.75, places=2)
        self.assertEqual(bet["legs"][0]["player_id"], 1)

    def test_parlay_falls_back_to_different_teams(self):
        bet = bt.choose_parlay(PICKS, PROJ, started={("FFF", "EEE")})
        self.assertEqual(sorted(l["player"] for l in bet["legs"]), ["P1", "P2", "P5"])
        self.assertIsNone(bt.choose_parlay(PICKS, PROJ, started={("FFF", "EEE"), ("DDD", "CCC")}))

    def test_locking_and_rows(self):
        bet = bt.choose_parlay(PICKS, PROJ)
        self.assertTrue(bt.legs_started(bet["legs"], {("FFF", "EEE")}))
        self.assertFalse(bt.legs_started(bet["legs"], set()))
        row = bt.to_row(bet, "2026-12-01", "2026-12-01:paper:parlay", now_iso="t")
        self.assertEqual((row["status"], row["mode"], row["source"], row["kind"]), ("pending", "paper", "auto", "parlay"))


def big_slate(n_games):
    """n_games games, each with one healthy player pick (strongest first) plus a
    second pick from game 0, so a same-game leg is available but must be skipped."""
    picks, proj = [], []
    for i in range(n_games):
        game = f"A{i}@H{i}"
        picks.append(pick(f"S{i}", f"H{i}", game, "PTS", 10, round(0.8 - i * 0.02, 2)))
        proj.append({"player": f"S{i}", "team": f"H{i}", "player_id": 100 + i, "matchup": game.replace("@", " @ "), "inj_status": ""})
    picks.insert(1, pick("Twin", "A0", "A0@H0", "REB", 6, 0.79))
    proj.append({"player": "Twin", "team": "A0", "player_id": 99, "matchup": "A0 @ H0", "inj_status": ""})
    return picks, proj


class ValueRuleTests(unittest.TestCase):
    def priced(self, picks, odds):
        return [{**x, "book_odds": odds.get(x["player"])} if x["player"] in odds else x for x in picks]

    def test_estimated_prices_never_pass(self):
        # An estimate is the model's own chance plus the book's cut, so it can't show value.
        picks, proj = big_slate(7)
        bets, skipped = bt.value_parlays(picks, proj)
        self.assertEqual(bets, [])
        self.assertEqual([s["name"] for s in skipped], ["parlay", "parlay4", "parlay5", "parlay6"])
        self.assertTrue(all("value can't be measured" in s["reason"] for s in skipped))

    def test_real_prices_with_value_are_placed(self):
        # Model 80% on each leg; the book prices each at -150 (60%): every leg and the parlay beat the book.
        picks, proj = big_slate(7)
        odds = {x["player"]: -150 for x in picks}
        bets, skipped = bt.value_parlays(self.priced(picks, odds), proj)
        self.assertEqual([len(b["legs"]) for b in bets], [3, 4, 5, 6])
        self.assertEqual(skipped, [])
        for b in bets:
            self.assertFalse(b["odds_estimated"])
            self.assertGreater(b["edge"], 0)
            self.assertNotIn("est.", b["label"])
            self.assertEqual(b["legs"][0]["book_odds"], -150)
        self.assertEqual(bt.slate_key("2026-12-29", bets[0]), "2026-12-29:paper:parlay")
        self.assertEqual(bt.slate_key("2026-12-29", bets[1]), "2026-12-29:paper:parlay4")

    def test_legs_the_book_prices_higher_are_left_out(self):
        # The book has S0, Twin and S1 at -900 (90%), above the model: those legs are dropped.
        picks, proj = big_slate(7)
        odds = {x["player"]: -150 for x in picks}
        odds.update({"S0": -900, "Twin": -900, "S1": -900})
        bets, skipped = bt.value_parlays(self.priced(picks, odds), proj)
        for b in bets:
            self.assertNotIn("S0", [l["player"] for l in b["legs"]])
            self.assertNotIn("S1", [l["player"] for l in b["legs"]])
        self.assertEqual([s["name"] for s in skipped], ["parlay6"])  # only 5 games left with value
        self.assertIn("too few legs with value", skipped[0]["reason"])

    def test_value_skip_reason(self):
        self.assertIsNone(bt.value_skip_reason({"odds_estimated": False, "edge": 0.02, "model_prob": .3, "book_prob": .28}))
        self.assertIn("no value", bt.value_skip_reason(
            {"odds_estimated": False, "edge": -0.01, "model_prob": .3, "book_prob": .31}))


class BigParlayTests(unittest.TestCase):
    def test_four_five_six_one_player_per_game(self):
        picks, proj = big_slate(7)
        bets, skipped = bt.choose_big_parlays(picks, proj)
        self.assertEqual(skipped, [])
        self.assertEqual([len(b["legs"]) for b in bets], [4, 5, 6])
        self.assertEqual([b["slate_name"] for b in bets], ["parlay4", "parlay5", "parlay6"])
        for b in bets:
            games = [l["matchup"] for l in b["legs"]]
            self.assertEqual(len(set(games)), len(games))
            self.assertNotIn("Twin", [l["player"] for l in b["legs"]])
            self.assertEqual(b["kind"], "parlay")
            self.assertTrue(b["odds_estimated"])
            self.assertIn(f"{len(b['legs'])}-player parlay", b["label"])
            self.assertEqual(b["stake"], 10.0)
        # The book's estimated cut grows with each leg: about 44% on six.
        six = bets[-1]
        self.assertAlmostEqual(six["model_prob"] * six["decimal_odds"], bt.PARLAY_LEG_FACTOR ** 6, places=2)
        self.assertLess(six["model_prob"], bets[0]["model_prob"])

    def test_sizes_that_cannot_be_filled_are_skipped(self):
        picks, proj = big_slate(5)
        bets, skipped = bt.choose_big_parlays(picks, proj)
        self.assertEqual([len(b["legs"]) for b in bets], [4, 5])
        self.assertEqual(skipped, [{"legs": 6, "games": 5}])
        bets, skipped = bt.choose_big_parlays(picks, proj, started={("H0", "A0"), ("H1", "A1")})
        self.assertEqual(bets, [])
        self.assertEqual([s["legs"] for s in skipped], [4, 5, 6])

    def test_three_player_parlay_unchanged(self):
        # The original parlay may still fall back to a second player from the same game.
        picks, proj = big_slate(2)
        bet = bt.choose_parlay(picks, proj)
        self.assertEqual(len(bet["legs"]), 3)
        self.assertIsNone(bt.choose_parlay(picks, proj, one_per_game=True))

    def test_slate_keys(self):
        picks, proj = big_slate(7)
        bets, _ = bt.choose_big_parlays(picks, proj)
        keys = [bt.slate_key("2026-12-28", b) for b in [bt.choose_game_bet(GAMES), bt.choose_parlay(PICKS, PROJ), *bets]]
        self.assertEqual(keys, ["2026-12-28:paper:game", "2026-12-28:paper:parlay", "2026-12-28:paper:parlay4",
                                "2026-12-28:paper:parlay5", "2026-12-28:paper:parlay6"])
        self.assertEqual(len(set(keys)), len(keys))
        self.assertEqual(bt.to_row(bets[0], "2026-12-28", keys[2], now_iso="t")["kind"], "parlay")

    def test_summary_by_size(self):
        def parlay(i, n, status, profit):
            return {"id": i, "bet_date": "2026-12-28", "kind": "parlay", "mode": "paper", "stake": 10, "status": status,
                    "profit": profit, "legs": [{"kind": "prop", "model_prob": 0.8, "result": "won"}] * n}
        s = bt.mode_summary([parlay(1, 3, "won", 5.0), parlay(2, 4, "lost", -10.0), parlay(3, 6, "pending", None),
                             parlay(4, 3, "lost", -10.0)])
        by = {r["legs"]: r for r in s["parlay_by_size"]}
        self.assertEqual(sorted(by), [3, 4, 6])
        self.assertEqual((by[3]["won"], by[3]["lost"], by[3]["profit"]), (1, 1, -5.0))
        self.assertEqual((by[4]["lost"], by[6]["pending"]), (1, 1))
        self.assertEqual(s["parlay"]["bets"], 4)
        doc = bt.build_history([parlay(1, 3, "won", 5.0)])
        self.assertEqual(doc["settings"]["parlay_sizes"], [3, 4, 5, 6])
        self.assertAlmostEqual(doc["settings"]["parlay_book_cut_max"], round(1 - bt.PARLAY_LEG_FACTOR ** 6, 3))


class GradeTests(unittest.TestCase):
    def setUp(self):
        self.game = {**bt.choose_game_bet(GAMES), "bet_date": "2026-12-01"}
        self.parlay = {**bt.choose_parlay(PICKS, PROJ), "bet_date": "2026-12-01"}
        self.day_after = date(2026, 12, 2)

    def test_game_won_and_lost(self):
        won = bt.grade_bet(self.game, {("DDD", "CCC"): (100, 104)}, {}, today=self.day_after, now_iso="t")
        self.assertEqual((won["status"], won["payout"], won["profit"]), ("won", 35.0, 25.0))
        lost = bt.grade_bet(self.game, {("DDD", "CCC"): (110, 104)}, {}, today=self.day_after)
        self.assertEqual((lost["status"], lost["payout"], lost["profit"]), ("lost", 0.0, -10.0))
        wait = bt.grade_bet(self.game, {}, {}, today=self.day_after)
        self.assertEqual(wait["status"], "pending")
        self.assertNotIn("profit", wait)

    def test_parlay_results(self):
        hit = {(1, "PTS"): 22, (5, "REB"): 9, (3, "PTS"): 15}
        won = bt.grade_bet(self.parlay, {}, hit, today=self.day_after)
        self.assertEqual(won["status"], "won")
        self.assertAlmostEqual(won["payout"], round(10 * self.parlay["decimal_odds"], 2), places=1)
        miss = bt.grade_bet(self.parlay, {}, {**hit, (3, "PTS"): 14}, today=self.day_after)
        self.assertEqual(miss["status"], "lost")
        # A lost leg settles the parlay even while another leg is ungraded.
        early = bt.grade_bet(self.parlay, {}, {(1, "PTS"): 5}, today=self.day_after)
        self.assertEqual(early["status"], "lost")
        self.assertEqual([l["result"] for l in early["legs"]], ["lost", "pending", "pending"])

    def test_void_legs(self):
        dnp = {(1, "PTS"): None, (5, "REB"): 9, (3, "PTS"): 15}
        out = bt.grade_bet(self.parlay, {}, dnp, today=self.day_after)
        two_legs = self.parlay["legs"][1]["decimal"] * self.parlay["legs"][2]["decimal"]
        self.assertEqual(out["status"], "won")
        self.assertAlmostEqual(out["payout"], round(10 * two_legs, 2), places=2)
        all_void = bt.grade_bet(self.parlay, {}, {(1, "PTS"): None, (5, "REB"): None, (3, "PTS"): None}, today=self.day_after)
        self.assertEqual((all_void["status"], all_void["profit"]), ("void", 0.0))
        # A game that never finished (postponed) is voided after a few days.
        stale = bt.grade_bet(self.game, {}, {}, today=date(2026, 12, 10))
        self.assertEqual(stale["status"], "void")


class SummaryTests(unittest.TestCase):
    def _bets(self, n_game_wins, n_game_losses, book_prob=0.5):
        bets, i = [], 0
        for status in ["won"] * n_game_wins + ["lost"] * n_game_losses:
            i += 1
            profit = 10.0 if status == "won" else -10.0
            bets.append({"id": i, "bet_date": f"2026-12-{(i % 28) + 1:02d}", "kind": "game", "mode": "paper", "stake": 10,
                         "status": status, "profit": profit, "payout": 10 + profit, "model_prob": 0.62,
                         "book_prob": book_prob, "edge": 0.12,
                         "legs": [{"kind": "game", "model_prob": 0.62, "result": status}]})
        return bets

    def test_totals_daily_and_calibration(self):
        bets = self._bets(3, 1) + [{"id": 99, "bet_date": "2026-12-01", "kind": "parlay", "mode": "paper", "stake": 10,
                                    "status": "pending", "legs": [{"kind": "prop", "model_prob": 0.85, "result": "won"},
                                                                  {"kind": "prop", "model_prob": 0.82, "result": "pending"}]}]
        s = bt.mode_summary(bets)
        self.assertEqual((s["totals"]["won"], s["totals"]["lost"], s["totals"]["pending"]), (3, 1, 1))
        self.assertEqual((s["totals"]["staked"], s["totals"]["profit"], s["totals"]["roi"]), (40.0, 20.0, 0.5))
        self.assertEqual(s["daily"][-1]["running"], 20.0)
        self.assertEqual(s["game_vs_book"]["win_rate"], 0.75)
        cal = {r["range"]: r for r in s["calibration"]["game"]}
        self.assertEqual((cal["60-70%"]["n"], cal["60-70%"]["hit_rate"]), (4, 0.75))
        player = {r["range"]: r for r in s["calibration"]["player"]}
        self.assertEqual(player["80-90%"]["n"], 1)
        self.assertEqual(s["verdict"]["level"], "early")

    def test_verdicts(self):
        self.assertEqual(bt.mode_summary(self._bets(20, 10))["verdict"]["level"], "beating")
        self.assertEqual(bt.mode_summary(self._bets(16, 14))["verdict"]["level"], "close")
        self.assertEqual(bt.mode_summary(self._bets(10, 20))["verdict"]["level"], "behind")

    def test_history_document(self):
        bets = self._bets(1, 1) + [{**self._bets(1, 0)[0], "id": 50, "mode": "real"}]
        doc = bt.build_history(bets, now=datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertEqual(doc["paper"]["totals"]["bets"], 2)
        self.assertEqual(doc["real"]["totals"]["bets"], 1)
        self.assertIsNone(bt.build_history(self._bets(1, 0))["real"])
        json.dumps(doc, default=str)


class EspnBoxScoreFrameTests(unittest.TestCase):
    def test_ids_match_projections(self):
        import grade_props
        import espn_players
        rows = [{"espn_id": "11", "player": "Known Guy", "team": "BOS", "pts": 30, "reb": 5, "ast": 7},
                {"espn_id": "22", "player": "Rookie", "team": "BOS", "pts": 4, "reb": 1, "ast": 0}]
        df = grade_props.espn_day_frame(rows, {"known guy": 123})
        actuals, played = grade_props.extract_actuals(df)
        self.assertEqual(actuals[123]["PTS"], 30.0)
        self.assertIn(espn_players.ESPN_ID_OFFSET + 22, actuals)
        self.assertEqual(played, {"BOS"})


@unittest.skipUnless(NODE, "node not installed")
class NodeTests(unittest.TestCase):
    def test_prop_picks_bridge(self):
        players = [{"matchup": "AAA @ BBB", "player": "P1", "team": "BBB", "proj_min": 34, "proj_pts": 26, "proj_reb": 5, "proj_ast": 4}]
        out = subprocess.run([NODE, str(ROOT / "scripts" / "prop_picks.js")], capture_output=True, text=True, check=True,
                             input=json.dumps({"players": players, "active": ["AAA@BBB"]}))
        picks = json.loads(out.stdout)
        self.assertTrue(picks and picks[0]["player"] == "P1" and picks[0]["gameKey"] == "AAA@BBB")

    def test_tracker_tab_renders(self):
        bets = [{**bt.choose_game_bet(GAMES), "id": 1, "bet_date": "2026-12-01", "mode": "paper", "status": "won",
                 "profit": 25.0, "payout": 35.0},
                {**bt.choose_parlay(PICKS, PROJ), "id": 2, "bet_date": "2026-12-02", "mode": "paper", "status": "pending"}]
        doc = bt.build_history(bets)
        script = ("const T=require(process.argv[1]);const el={innerHTML:''};"
                  "T.render(el, JSON.parse(process.argv[2]), null);process.stdout.write(el.innerHTML);"
                  "const e2={innerHTML:''};T.render(e2,null,null);process.stdout.write('|||'+e2.innerHTML);")
        out = subprocess.run([NODE, "-e", script, str(ROOT / "tracker.js"), json.dumps(doc, default=str)],
                             capture_output=True, text=True, check=True).stdout
        html, empty = out.split("|||")
        for text in ("CCC to win (+250)", "3-player parlay", "Waiting on results", "+$25.00", "est.", "3-pick parlay"):
            self.assertIn(text, html)
        for bad in ("undefined", "NaN", "null%"):
            self.assertNotIn(bad, html)
        self.assertIn("No bets yet", empty)

    def test_tracker_shows_parlays_by_size(self):
        picks, proj = big_slate(7)
        big, _ = bt.choose_big_parlays(picks, proj)
        bets = [{**bt.choose_parlay(PICKS, PROJ), "id": 2, "bet_date": "2026-12-02", "mode": "paper", "status": "won",
                 "profit": 8.0, "payout": 18.0}]
        bets += [{**b, "id": 10 + i, "bet_date": "2026-12-02", "mode": "paper", "status": "lost", "profit": -10.0,
                  "payout": 0.0} for i, b in enumerate(big)]
        doc = bt.build_history(bets)
        script = ("const T=require(process.argv[1]);const el={innerHTML:''};"
                  "T.render(el, JSON.parse(process.argv[2]), null);process.stdout.write(el.innerHTML);")
        html = subprocess.run([NODE, "-e", script, str(ROOT / "tracker.js"), json.dumps(doc, default=str)],
                              capture_output=True, text=True, check=True).stdout
        for text in ("Parlays by size", "6-pick parlay", "4, 5 and 6-player parlay", "rising to about 44%"):
            self.assertIn(text, html)
        for bad in ("undefined", "NaN", "null%"):
            self.assertNotIn(bad, html)

    def test_encrypted_file_round_trip(self):
        doc = bt.build_history([{**bt.choose_game_bet(GAMES), "id": 1, "bet_date": "2026-12-01", "mode": "paper",
                                 "status": "won", "profit": 25.0, "payout": 35.0}])
        plain = json.dumps(doc, default=str)
        enc = str(ROOT / "scripts" / "encrypt_bets.js")
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "bet_history.enc.json")
            run = lambda text, pw: subprocess.run([NODE, enc, out], input=text, capture_output=True, text=True,  # noqa: E731
                                                  env={**os.environ, "TRACKER_PASSWORD": pw}, check=True).stdout.strip()
            self.assertEqual(run(plain, "correct horse battery"), "written")
            stored = Path(out).read_text()
            self.assertNotIn("CCC", stored)  # nothing readable without the password
            # Only the timestamp changed: the file is left alone (no commit every run).
            self.assertEqual(run(json.dumps({**doc, "generated_at": "later"}, default=str), "correct horse battery"), "unchanged")
            self.assertEqual(Path(out).read_text(), stored)
            # The page's browser decryption (WebCrypto) opens it; a wrong password doesn't.
            script = ("const T=require(process.argv[1]);const fs=require('fs');const doc=JSON.parse(fs.readFileSync(process.argv[2]));"
                      "const s=globalThis.crypto.subtle;(async()=>{const h=await T.decrypt(doc,'correct horse battery',s);"
                      "let bad='opened';try{await T.decrypt(doc,'wrong',s);}catch(e){bad='refused';}"
                      "process.stdout.write(h.bets[0].label+'|'+bad);})();")
            res = subprocess.run([NODE, "-e", script, str(ROOT / "tracker.js"), out], capture_output=True, text=True, check=True)
            self.assertEqual(res.stdout, "CCC to win (+250)|refused")
        # The public page has no tracker; the private page loads tracker.js.
        self.assertNotIn("tracker.js", (ROOT / "index.html").read_text(encoding="utf-8-sig"))
        self.assertIn("tracker.js", (ROOT / "tracker.html").read_text())


if __name__ == "__main__":
    unittest.main()
