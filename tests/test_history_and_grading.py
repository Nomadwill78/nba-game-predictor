import unittest

import pandas as pd

from tests import _path  # noqa: F401
import export_history as eh
import grade_games as gg
import grade_props as gp


class HistoryTests(unittest.TestCase):
    def test_build_history(self):
        preds = [
            {"game_date": "2026-12-01", "predicted_margin": 5, "actual_margin": 9, "market_margin": 7},
            {"game_date": "2026-12-01", "predicted_margin": -3, "actual_margin": -3, "market_margin": None},
            {"game_date": "2026-12-02", "predicted_margin": 2, "actual_margin": -2, "market_margin": 1},
            {"game_date": "2026-12-02", "predicted_margin": 2, "actual_margin": None, "market_margin": 1},  # ungraded
        ]
        doc = eh.build_history([{"effective_date": "2026-12-02", "net_rating_weight": 0.66}], preds,
                               [{"stat": "PTS", "projection": 20, "actual": 25},
                                {"stat": "PTS", "projection": 20, "actual": None}])
        t = doc["totals"]
        self.assertEqual((t["n"], t["market_n"]), (3, 2))
        self.assertEqual((t["model_mae_on_market"], t["market_mae"]), (4.0, 2.5))
        self.assertEqual([d["date"] for d in doc["daily"]], ["2026-12-01", "2026-12-02"])
        self.assertEqual(doc["props"]["PTS"], {"n": 1, "mae": 5.0, "bias": 5.0})
        self.assertEqual(doc["weights"][0]["net_rating_weight"], 0.66)

    def test_empty(self):
        doc = eh.build_history([], [], [])
        self.assertEqual(doc["totals"]["n"], 0)
        self.assertEqual(doc["daily"], [])


class GradingTests(unittest.TestCase):
    def test_finals_only(self):
        header = pd.DataFrame([
            {"GAME_ID": "1", "HOME_TEAM_ID": 10, "VISITOR_TEAM_ID": 20, "GAME_STATUS_ID": 3},
            {"GAME_ID": "2", "HOME_TEAM_ID": 30, "VISITOR_TEAM_ID": 40, "GAME_STATUS_ID": 2}])
        line = pd.DataFrame([
            {"GAME_ID": "1", "TEAM_ID": 10, "PTS": 110}, {"GAME_ID": "1", "TEAM_ID": 20, "PTS": 101},
            {"GAME_ID": "2", "TEAM_ID": 30, "PTS": 50}, {"GAME_ID": "2", "TEAM_ID": 40, "PTS": 48}])
        self.assertEqual(gg.extract_finals(header, line), {"1": (110, 101)})
        self.assertEqual(gg.extract_finals(header.drop(columns=["GAME_STATUS_ID"]), line), {})

    def test_prop_grading(self):
        df = pd.DataFrame([{"PLAYER_ID": 1, "TEAM_ABBREVIATION": "BOS", "PTS": 30, "REB": 5, "AST": 7}])
        actuals, played = gp.extract_actuals(df)
        pending = [
            {"game_date": "d", "player_id": 1, "stat": "AST", "team": "BOS", "projection": 5.0},
            {"game_date": "d", "player_id": 2, "stat": "PTS", "team": "BOS", "projection": 9.0},   # DNP
            {"game_date": "d", "player_id": 3, "stat": "PTS", "team": "LAL", "projection": 9.0},   # game not in logs yet
        ]
        out = gp.grade_rows(pending, actuals, played, "now")
        self.assertEqual(len(out), 2)
        self.assertEqual((out[0]["actual"], out[0]["error"]), (7.0, 2.0))
        self.assertIsNone(out[1]["actual"])


if __name__ == "__main__":
    unittest.main()
