import unittest
from datetime import date

import pandas as pd

from tests import _path  # noqa: F401
import nba_common as nc


class MarketTests(unittest.TestCase):
    def test_spread_details(self):
        self.assertEqual(nc.parse_spread_details("POR -4.5", "CHA", "POR"), -4.5)  # away favored
        self.assertEqual(nc.parse_spread_details("ATL -4.5", "ATL", "ORL"), 4.5)   # home favored
        self.assertEqual(nc.parse_spread_details("EVEN", "ATL", "ORL"), 0.0)
        self.assertIsNone(nc.parse_spread_details("OFF", "ATL", "ORL"))
        self.assertIsNone(nc.parse_spread_details(None, "ATL", "ORL"))
        self.assertEqual(nc.parse_spread_details("GS -3", "GSW", "LAL"), 3.0)      # ESPN abbreviation mapping

    def test_scoreboard(self):
        sb = {"events": [
            {"competitions": [{"competitors": [
                {"homeAway": "home", "team": {"abbreviation": "NY"}},
                {"homeAway": "away", "team": {"abbreviation": "WSH"}}],
                "odds": [{"details": "NY -9.5"}]}]},
            {"competitions": [{"competitors": [], "odds": []}]},  # malformed: skipped
        ]}
        self.assertEqual(nc.parse_market_margins(sb), {("NYK", "WAS"): 9.5})


class InjuryTests(unittest.TestCase):
    def test_names_and_status(self):
        self.assertEqual(nc.norm_name("Dennis Schröder Jr."), "dennis schroder")
        self.assertEqual(nc.status_weight("Out"), 1.0)
        self.assertEqual(nc.status_weight("Out For Season"), 1.0)
        self.assertEqual(nc.status_weight("Day-To-Day"), 0.3)
        self.assertEqual(nc.status_weight("Available"), 0.0)

    def test_parse_and_loss(self):
        inj = nc.parse_injuries(
            {"injuries": [{"displayName": "Boston Celtics", "injuries": [
                {"athlete": {"displayName": "Star Guy"}, "status": "Out"},
                {"athlete": {"displayName": "Role Man"}, "status": "Day-To-Day"}]}]},
            {"celtics": "BOS"})
        self.assertEqual(inj, {"BOS": [("star guy", "Out"), ("role man", "Day-To-Day")]})
        values = {"BOS": {"star guy": (30.0, 34.0), "role man": (10.0, 20.0)}}
        self.assertAlmostEqual(nc.injury_loss("BOS", inj, values), 30.0 + 0.3 * 10.0)
        self.assertEqual(nc.injury_loss("LAL", inj, values), 0.0)

    def test_player_values(self):
        df = pd.DataFrame([
            {"PLAYER_NAME": "A B", "TEAM_ABBREVIATION": "BOS", "GAME_DATE": "2026-12-01", "MIN": 30, "PTS": 20, "REB": 10, "AST": 10},
            {"PLAYER_NAME": "Bench Guy", "TEAM_ABBREVIATION": "BOS", "GAME_DATE": "2026-12-01", "MIN": 5, "PTS": 2, "REB": 1, "AST": 0},
        ])
        vals = nc.player_values(df)
        self.assertAlmostEqual(vals["BOS"]["a b"][0], 20 + 7 + 5)
        self.assertNotIn("bench guy", vals["BOS"])  # under the minutes floor
        self.assertEqual(nc.player_values(df.drop(columns=["PTS"])), {})


class RestTests(unittest.TestCase):
    def test_b2b(self):
        df = pd.DataFrame({"TEAM_ID": [1, 2], "GAME_DATE": ["2026-12-18", "2026-12-17"]})
        self.assertEqual(nc.b2b_team_ids(df, date(2026, 12, 19)), {1})
        self.assertIsNone(nc.b2b_team_ids(df.drop(columns=["TEAM_ID"]), date(2026, 12, 19)))


class AnchorTests(unittest.TestCase):
    def test_anchor_starts_from_the_line(self):
        # Book HOU by 17.5, model HOU by 6.2: the pick stays near the book.
        self.assertEqual(nc.anchor_margin(6.2, 17.5, k=0.2), 15.2)
        self.assertEqual(nc.anchor_margin(6.2, 17.5, k=0.0), 17.5)
        self.assertEqual(nc.anchor_margin(6.2, 17.5, k=1.0), 6.2)

    def test_anchor_without_a_line_uses_the_model(self):
        self.assertEqual(nc.anchor_margin(4.0, None), 4.0)
        self.assertEqual(nc.anchor_margin(None, -3.5), -3.5)
        self.assertIsNone(nc.anchor_margin(None, None))

    def test_fit_k(self):
        # actual = market + 0.3 x (model - market) exactly -> k = 0.3
        rows = [(m + d, m, m + 0.3 * d) for m, d in [(2, 4), (-5, -6), (8, 3), (0, -2)]]
        self.assertAlmostEqual(nc.fit_anchor_k(rows), 0.3)
        # Model worse than useless -> clipped at 0; nothing to fit -> None.
        self.assertEqual(nc.fit_anchor_k([(m + d, m, m - d) for m, d in [(1, 3), (2, -4)]]), 0.0)
        self.assertIsNone(nc.fit_anchor_k([(5, 5, 9), (None, 1, 2)]))


class SupabaseUrlTests(unittest.TestCase):
    def test_clean_url(self):
        for raw in ("https://x.supabase.co", "https://x.supabase.co/", " https://x.supabase.co/rest/v1/ "):
            self.assertEqual(nc.clean_supabase_url(raw), "https://x.supabase.co")

if __name__ == "__main__":
    unittest.main()
