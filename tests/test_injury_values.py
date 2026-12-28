import unittest
from datetime import date, datetime, timezone
from unittest import mock

import pandas as pd

from tests import _path  # noqa: F401
from tests.test_espn_players import athlete, summary
import espn_players as ep
import fetch_nba_games as f
import nba_common as nc


def row(name, team, day, mins, pts, reb, ast, espn_id=None):
    return {"espn_id": espn_id or name, "player": name, "team": team, "date": day,
            "min": mins, "pts": pts, "reb": reb, "ast": ast}


class EspnInjuryValueTests(unittest.TestCase):
    def test_formula_and_last_ten_games(self):
        games = [row("Star", "HOU", f"2026-12-{d:02d}", 34, 20, 10, 5) for d in range(1, 13)]
        games[0]["pts"] = 99  # oldest of 12 games: outside the last 10
        vals = ep.injury_player_values(games)
        value, avg_min = vals["HOU"]["star"]
        self.assertAlmostEqual(value, 20 + 0.7 * 5 + 0.5 * 10)
        self.assertAlmostEqual(avg_min, 34)

    def test_bench_players_skipped(self):
        vals = ep.injury_player_values([row("Bench", "HOU", "2026-12-01", 9, 4, 2, 1)])
        self.assertEqual(vals, {})

    def test_traded_player_counts_for_newest_team(self):
        vals = ep.injury_player_values([row("Mover", "OKC", "2026-12-01", 30, 10, 5, 5, "7"),
                                        row("Mover", "HOU", "2026-12-05", 30, 10, 5, 5, "7")])
        self.assertIn("mover", vals["HOU"])
        self.assertNotIn("OKC", vals)

    def test_same_scale_as_stats_nba_path(self):
        """Same games give the same numbers as nba_common.player_values (what injury_scale was tuned on)."""
        games = [row("Dennis Schröder Jr.", "SAC", f"2026-12-{d:02d}", 28 + d % 5, 10 + d, 3 + d % 4, 6, "5")
                 for d in range(1, 15)]
        espn = ep.injury_player_values(games)
        df = pd.DataFrame([{"PLAYER_NAME": g["player"], "TEAM_ABBREVIATION": g["team"], "GAME_DATE": g["date"],
                            "MIN": g["min"], "PTS": g["pts"], "REB": g["reb"], "AST": g["ast"]} for g in games])
        nba = nc.player_values(df)
        self.assertEqual(set(espn["SAC"]), set(nba["SAC"]))
        for name in nba["SAC"]:
            self.assertAlmostEqual(espn["SAC"][name][0], nba["SAC"][name][0])
            self.assertAlmostEqual(espn["SAC"][name][1], nba["SAC"][name][1])

    def test_injury_report_names_match_box_score_names(self):
        """ESPN injury names and ESPN box score names normalize to the same key."""
        report = {"injuries": [{"displayName": "Sacramento Kings", "injuries": [
            {"athlete": {"displayName": "Dennis Schröder Jr."}, "status": "Out"}]}]}
        injuries = nc.parse_injuries(report, {"kings": "SAC"})
        vals = ep.injury_player_values([row("Dennis Schroder", "SAC", "2026-12-20", 30, 15, 4, 7)])
        self.assertAlmostEqual(nc.injury_loss("SAC", injuries, vals), 15 + 0.7 * 7 + 0.5 * 4)

    def test_fetch_end_to_end_keeps_only_requested_teams(self):
        game = summary("NY", "BOS",
                       [athlete("1", "Jalen Brunson", 36, "10-20", "5-6", 1, 4, 7, 3, 28)],
                       [athlete("4", "Jayson Tatum", 38, "12-25", "4-5", 2, 9, 5, 2, 30)])

        def fake_day(day):
            return [{"event_id": "e" + day.isoformat(), "date": day.isoformat(), "home": "NYK", "away": "BOS",
                     "completed": True}]
        vals = ep.fetch_injury_values({"NYK"}, date(2026, 12, 25), per_team=3,
                                      fetch_day=fake_day, fetch_event=lambda eid: game)
        self.assertEqual(set(vals), {"NYK"})
        self.assertAlmostEqual(vals["NYK"]["jalen brunson"][0], 28 + 0.7 * 7 + 0.5 * 4)

    def test_fetch_raises_when_nothing_usable(self):
        with self.assertRaises(RuntimeError):
            ep.fetch_injury_values({"NYK"}, date(2026, 12, 25), per_team=2, fetch_day=lambda d: [])


class InjuryValueSourceTests(unittest.TestCase):
    TODAY = datetime(2026, 12, 27, 18, tzinfo=timezone.utc)
    INJ = {"HOU": [("star", "Out")]}
    VALS = {"HOU": {"star": (30.0, 35.0)}}

    def setUp(self):
        self._down = f._stats_down

    def tearDown(self):
        f._stats_down = self._down

    def test_espn_used_when_stats_nba_is_down(self):
        f._stats_down = True
        with mock.patch.object(ep, "fetch_injury_values", return_value=self.VALS) as fetch:
            vals, src = f.injury_values(self.INJ, {"HOU", "OKC"}, self.TODAY)
        self.assertEqual((vals, src), (self.VALS, "espn"))
        fetch.assert_called_once_with({"HOU", "OKC"}, self.TODAY.date())

    def test_espn_used_when_stats_nba_call_fails(self):
        f._stats_down = False
        with mock.patch.object(f, "_retry_nba_call", side_effect=RuntimeError("blocked")), \
                mock.patch.object(ep, "fetch_injury_values", return_value=self.VALS), \
                mock.patch.object(f, "warn"):
            self.assertEqual(f.injury_values(self.INJ, {"HOU"}, self.TODAY)[1], "espn")

    def test_stats_nba_preferred_when_it_answers(self):
        f._stats_down = False
        logs = pd.DataFrame({"GAME_DATE": ["2026-12-26"]})
        with mock.patch.object(f, "_retry_nba_call", return_value=logs), \
                mock.patch.object(nc, "player_values", return_value=self.VALS), \
                mock.patch.object(ep, "fetch_injury_values") as espn:
            self.assertEqual(f.injury_values(self.INJ, {"HOU"}, self.TODAY), (self.VALS, "nba"))
        espn.assert_not_called()

    def test_stale_stats_nba_logs_fall_back_to_espn(self):
        f._stats_down = False
        logs = pd.DataFrame({"GAME_DATE": ["2026-12-17"]})
        with mock.patch.object(f, "_retry_nba_call", return_value=logs), \
                mock.patch.object(ep, "fetch_injury_values", return_value=self.VALS), \
                mock.patch.object(f, "warn"):
            self.assertEqual(f.injury_values(self.INJ, {"HOU"}, self.TODAY)[1], "espn")

    def test_loud_when_everything_fails(self):
        f._stats_down = True
        with mock.patch.object(ep, "fetch_injury_values", side_effect=RuntimeError("ESPN down")), \
                mock.patch.object(f, "warn") as warn:
            self.assertEqual(f.injury_values(self.INJ, {"HOU"}, self.TODAY), ({}, "off"))
        self.assertIn("INJURY ADJUSTMENT OFF", warn.call_args[0][0])

    def test_loud_when_no_injury_report(self):
        with mock.patch.object(f, "warn") as warn:
            self.assertEqual(f.injury_values({}, {"HOU"}, self.TODAY), ({}, "off"))
        self.assertIn("INJURY ADJUSTMENT OFF", warn.call_args[0][0])

    def test_adjustment_reaches_the_margin(self):
        """A valued star out for the home team lowers the home margin (capped at 8)."""
        w = dict(f.DEFAULT_WEIGHTS)
        inj_diff = nc.injury_loss("OKC", self.INJ, self.VALS) - nc.injury_loss("HOU", self.INJ, self.VALS)
        _, _, _, inj_adj = f.project_margin(0, 0, False, False, inj_diff, w)
        self.assertAlmostEqual(inj_adj, -0.15 * 30.0)

    def test_summary_line_names_counted_players(self):
        line = f.injury_summary("OKC", "HOU", self.INJ, self.VALS, -4.5)
        self.assertIn("adj -4.50", line)
        self.assertIn("star (Out, 30.0)", line)
        self.assertIn("OKC: none counted", line)


if __name__ == "__main__":
    unittest.main()
