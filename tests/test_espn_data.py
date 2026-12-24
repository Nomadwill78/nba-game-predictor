import unittest

from tests import _path  # noqa: F401
import espn_data as ed


def event(eid, day, home, away, hs=None, as_=None, completed=False):
    return {
        "id": eid,
        "date": f"{day}T00:30Z",
        "status": {"type": {"completed": completed}},
        "competitions": [{"competitors": [
            {"homeAway": "home", "team": {"abbreviation": home}, "score": None if hs is None else str(hs)},
            {"homeAway": "away", "team": {"abbreviation": away}, "score": None if as_ is None else str(as_)},
        ]}],
    }


SCOREBOARD = {"events": [
    event("1", "2026-12-01", "NY", "BOS", 110, 100, completed=True),
    event("2", "2026-12-02", "BOS", "GS", 120, 101, completed=True),
    event("3", "2026-12-03", "GS", "NY", 99, 104, completed=True),
    event("4", "2026-12-04", "BOS", "NY", 0, 0),                      # not played yet
    {"competitions": [{"competitors": []}]},                          # malformed: skipped
]}


class ParseTests(unittest.TestCase):
    def test_parse(self):
        games = ed.parse_scoreboard_games(SCOREBOARD)
        self.assertEqual(len(games), 4)
        self.assertEqual(games[0], {"event_id": "1", "date": "2026-12-01", "home": "NYK", "away": "BOS",
                                    "home_score": 110, "away_score": 100, "completed": True, "started": True})
        self.assertEqual(games[1]["away"], "GSW")  # ESPN abbreviation mapped to nba_api style

    def test_preseason_skipped(self):
        pre = event("7", "2026-10-05", "NY", "BOS", 90, 80, completed=True)
        pre["season"] = {"type": 1}
        reg = event("8", "2026-10-25", "NY", "BOS", 90, 80, completed=True)
        reg["season"] = {"type": 2}
        games = ed.parse_scoreboard_games({"events": [pre, reg]})
        self.assertEqual([g["event_id"] for g in games], ["8"])

    def test_finals_skip_unfinished(self):
        finals = ed.finals_by_matchup(ed.parse_scoreboard_games(SCOREBOARD))
        self.assertEqual(finals[("NYK", "BOS")], (110, 100))
        self.assertNotIn(("BOS", "NYK"), finals)


class StrengthTests(unittest.TestCase):
    def test_margins(self):
        games = ed.parse_scoreboard_games(SCOREBOARD)
        m = ed.team_margins(games)
        self.assertEqual(m["NYK"], round((10 + 5) / 2, 2))
        self.assertEqual(m["BOS"], round((-10 + 19) / 2, 2))
        self.assertEqual(m["GSW"], round((-19 - 5) / 2, 2))

    def test_last_n_uses_newest(self):
        games = ed.parse_scoreboard_games(SCOREBOARD)
        self.assertEqual(ed.team_margins(games, last_n=1)["NYK"], 5.0)

    def test_played_on(self):
        games = ed.parse_scoreboard_games(SCOREBOARD)
        self.assertEqual(ed.played_on(games, "2026-12-02"), {"BOS", "GSW"})
        self.assertEqual(ed.played_on(games, "2026-12-09"), set())


class SeasonFetchTests(unittest.TestCase):
    def setUp(self):
        self._orig = ed.fetch_games
        ed._cache.clear()

    def tearDown(self):
        ed.fetch_games = self._orig

    def test_falls_back_to_one_day_at_a_time(self):
        from datetime import date
        calls = []

        def fake(start, end=None):
            calls.append((start, end))
            if end is not None:
                raise RuntimeError("400 Bad Request")
            return [{"date": start.isoformat()}] if start.day == 2 else []

        ed.fetch_games = fake
        games = ed.fetch_season_games(date(2026, 10, 4))  # season from Oct 1, through Oct 3
        self.assertEqual(games, [{"date": "2026-10-02"}])
        self.assertEqual(len([c for c in calls if c[1] is None]), 3)

    def test_range_used_when_it_works(self):
        from datetime import date
        ed.fetch_games = lambda start, end=None: [{"date": "x"}] if end else self.fail("per-day call")
        self.assertEqual(ed.fetch_season_games(date(2026, 10, 4)), [{"date": "x"}])


class DateTests(unittest.TestCase):
    def test_season_start(self):
        from datetime import date
        self.assertEqual(ed.season_start(date(2026, 12, 22)), date(2026, 10, 1))
        self.assertEqual(ed.season_start(date(2027, 3, 5)), date(2026, 10, 1))


class StartedTests(unittest.TestCase):
    def test_started_matchups(self):
        def ev(home, away, state):
            return {"date": "2026-12-25T17:00Z", "status": {"type": {"state": state}}, "competitions": [{"competitors": [
                {"homeAway": "home", "team": {"abbreviation": home}},
                {"homeAway": "away", "team": {"abbreviation": away}}]}]}
        games = ed.parse_scoreboard_games({"events": [ev("NY", "CLE", "in"), ev("LAL", "DEN", "pre"), ev("BOS", "PHI", "post")]})
        self.assertEqual(ed.started_matchups(games), {("NYK", "CLE"), ("BOS", "PHI")})

if __name__ == "__main__":
    unittest.main()
