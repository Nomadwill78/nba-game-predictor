import unittest
from datetime import date

import pandas as pd

from tests import _path  # noqa: F401
import espn_players as ep
import fetch_player_props as fpp

LABELS = ["MIN", "FG", "3PT", "FT", "OREB", "DREB", "REB", "AST", "STL", "BLK", "TO", "PF", "+/-", "PTS"]


def athlete(aid, name, mins, fg, ft, oreb, reb, ast, to, pts, dnp=False):
    stats = [] if dnp else [str(mins), fg, "0-0", ft, str(oreb), "0", str(reb), str(ast), "0", "0", str(to), "0", "0", str(pts)]
    return {"athlete": {"id": aid, "displayName": name}, "didNotPlay": dnp, "stats": stats}


def summary(home, away, home_players, away_players):
    return {"boxscore": {"players": [
        {"team": {"abbreviation": away}, "statistics": [{"labels": LABELS, "athletes": away_players}]},
        {"team": {"abbreviation": home}, "statistics": [{"labels": LABELS, "athletes": home_players}]},
    ]}}


GAME = summary(
    "NY", "BOS",
    [athlete("1", "Jalen Brunson", 36, "10-20", "5-6", 1, 4, 7, 3, 28),
     athlete("2", "Bench Guy", 0, "0-0", "0-0", 0, 0, 0, 0, 0),
     athlete("3", "Hurt Guy", 0, "", "", 0, 0, 0, 0, 0, dnp=True)],
    [athlete("4", "Jayson Tatum", 38, "12-25", "4-5", 2, 9, 5, 2, 30)],
)


class ParseTests(unittest.TestCase):
    def test_players_and_possessions(self):
        players, teams = ep.parse_box_score(GAME)
        self.assertEqual({p["player"] for p in players}, {"Jalen Brunson", "Jayson Tatum"})  # 0 min / DNP dropped
        brunson = next(p for p in players if p["player"] == "Jalen Brunson")
        self.assertEqual((brunson["team"], brunson["min"], brunson["pts"], brunson["reb"], brunson["ast"]),
                         ("NYK", 36.0, 28.0, 4.0, 7.0))
        nyk = next(t for t in teams if t["team"] == "NYK")
        self.assertEqual(nyk["opp"], "BOS")
        self.assertAlmostEqual(nyk["poss"], 20 - 1 + 3 + 0.44 * 6)

    def test_keys_instead_of_labels_and_minute_clock(self):
        g = summary("GS", "LAL", [athlete("9", "Steph", "34:30", "9-18", "2-2", 0, 5, 6, 2, 26)],
                    [athlete("8", "LeBron", 35, "9-17", "3-4", 1, 8, 8, 4, 24)])
        for side in g["boxscore"]["players"]:
            blk = side["statistics"][0]
            blk["keys"] = ["minutes", "fieldGoalsMade-fieldGoalsAttempted", "x", "freeThrowsMade-freeThrowsAttempted",
                           "offensiveRebounds", "d", "rebounds", "assists", "s", "b", "turnovers", "f", "pm", "points"]
            del blk["labels"]
        players, teams = ep.parse_box_score(g)
        steph = next(p for p in players if p["player"] == "Steph")
        self.assertAlmostEqual(steph["min"], 34.5)
        self.assertEqual({t["team"] for t in teams}, {"GSW", "LAL"})

    def test_unusable_payload(self):
        self.assertEqual(ep.parse_box_score({}), ([], []))
        self.assertEqual(ep.parse_box_score({"boxscore": {"players": [{"team": {}}]}}), ([], []))


class AggregateTests(unittest.TestCase):
    def test_player_rows_rolling(self):
        rows = [{"espn_id": "1", "player": "A", "team": "NYK", "date": f"2026-12-{d:02d}",
                 "min": 30.0, "pts": float(d), "reb": 5.0, "ast": 2.0} for d in range(1, 13)]
        out = ep.player_rows(rows + [{"espn_id": "2", "player": "B", "team": "NYK", "date": "2026-12-10",
                                      "min": 10.0, "pts": 2.0, "reb": 1.0, "ast": 0.0}], 10, 18.0)
        self.assertEqual(len(out), 1)  # B under the minutes floor
        a = out[0]
        self.assertEqual(a["last5_pts"], [12, 11, 10, 9, 8])  # newest first
        self.assertEqual(a["ppm"], round(sum(range(3, 13)) / 300, 4))  # last 10 games only
        self.assertEqual(a["base_min"], 30.0)

    def test_team_metrics_relative_to_average(self):
        t = [
            {"date": "d1", "team": "NYK", "opp": "BOS", "pts": 110, "poss": 100},
            {"date": "d1", "team": "BOS", "opp": "NYK", "pts": 90, "poss": 100},
        ]
        m = ep.team_metrics(t)
        self.assertEqual(m["NYK"]["def_rtg"], 90.0)
        self.assertEqual(m["BOS"]["def_rtg"], 110.0)
        self.assertEqual(m["NYK"]["def_mult"], 0.9)
        self.assertEqual(m["NYK"]["pace_mult"], 1.0)
        self.assertEqual(ep.team_metrics([{"date": "d", "team": "X", "opp": "Y", "pts": 1, "poss": None}]), {})

    def test_recent_games_stops_when_full(self):
        calls = []

        def fake_day(day):
            calls.append(day)
            return [{"event_id": day.isoformat(), "date": day.isoformat(), "home": "NYK", "away": "BOS",
                     "completed": True}]
        got = ep.recent_team_games({"NYK"}, date(2026, 12, 25), 3, fetch_day=fake_day)
        self.assertEqual(len(got), 3)
        self.assertEqual(len(calls), 3)

    def test_fetch_player_data_end_to_end(self):
        def fake_day(day):
            return [{"event_id": "e" + day.isoformat(), "date": day.isoformat(), "home": "NYK", "away": "BOS",
                     "completed": True}]
        metrics, players = ep.fetch_player_data({"NYK", "BOS"}, date(2026, 12, 25), {"NYK": 1, "BOS": 2}, 3, 18.0,
                                                fetch_day=fake_day, fetch_event=lambda eid: GAME)
        names = {p["player_name"]: p for p in players}
        self.assertIn("Jalen Brunson", names)
        self.assertEqual(names["Jalen Brunson"]["team_id"], 1)
        self.assertIsInstance(names["Jalen Brunson"]["player_id"], int)
        self.assertEqual(set(metrics), {1, 2})


class FallbackTests(unittest.TestCase):
    def test_stale_check(self):
        self.assertTrue(fpp.logs_are_stale(date(2026, 12, 18), date(2026, 12, 25)))
        self.assertFalse(fpp.logs_are_stale(date(2026, 12, 23), date(2026, 12, 25)))
        self.assertTrue(fpp.logs_are_stale(None, date(2026, 12, 25)))

    def test_uses_espn_when_nba_fails(self):
        def boom():
            raise TimeoutError("stats.nba.com timed out")
        df = pd.DataFrame([{"player_name": "A"}])
        _, got, src = fpp.load_player_inputs([], {}, nba_fetch=boom, espn_fetch=lambda g, m: ({1: {}}, df))
        self.assertEqual(src, "ESPN")
        self.assertEqual(len(got), 1)

    def test_uses_espn_when_nba_stale(self):
        stale = pd.DataFrame([{"player_name": "old"}])
        fresh = pd.DataFrame([{"player_name": "new"}])
        _, got, src = fpp.load_player_inputs(
            [], {}, nba_fetch=lambda: ({}, stale, date(2026, 1, 1)), espn_fetch=lambda g, m: ({}, fresh))
        self.assertEqual((src, got["player_name"][0]), ("ESPN", "new"))

    def test_both_fail_returns_empty(self):
        def boom(*a):
            raise RuntimeError("down")
        _, got, src = fpp.load_player_inputs([], {}, nba_fetch=boom, espn_fetch=boom)
        self.assertTrue(got.empty)
        self.assertEqual(src, "none")


if __name__ == "__main__":
    unittest.main()
