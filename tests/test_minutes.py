"""Minutes projection (minutes.py)."""
import unittest

from tests import _path  # noqa: F401
import minutes as mm


def games(mins, start=20):
    """Newest first, one game a day counting back from Dec `start`."""
    return [{"min": m, "date": f"2026-12-{start - i:02d}"} for i, m in enumerate(mins)]


class MinutesTests(unittest.TestCase):
    def test_steady_player(self):
        self.assertEqual(mm.project_minutes(games([32] * 10)), 32.0)

    def test_recent_games_count_more(self):
        rising = mm.project_minutes(games([36, 36, 36, 28, 28, 28, 28, 28, 28, 28]))
        self.assertGreater(rising, 30.4)  # the plain 10-game average
        self.assertLess(rising, 36.0)

    def test_early_exit_is_left_out(self):
        g = games([30, 7, 30, 30, 30, 30])
        self.assertEqual(mm.project_minutes(g), 30.0)
        self.assertEqual(mm.old_minutes(g), 25.4)

    def test_return_from_absence_is_trimmed(self):
        g = games([30] * 6, start=17)  # played Dec 12-17
        team = {f"2026-12-{d:02d}" for d in range(12, 21)}  # team also played Dec 18-20 without him
        self.assertEqual(mm.missed_recent(g, team), 3)
        self.assertEqual(mm.project_minutes(g, team), 27.0)
        self.assertEqual(mm.project_minutes(g, {f"2026-12-{d:02d}" for d in range(12, 18)}), 30.0)

    def test_traded_player_old_team_game_on_same_date(self):
        old = [dict(g, team="BOS") for g in games([30] * 5, start=19)]  # Dec 15-19
        g = [dict(games([30])[0], team="NYK")] + old  # first NYK game Dec 20
        nyk = {"2026-12-18", "2026-12-19", "2026-12-20"}
        self.assertEqual(mm.missed_recent(g, nyk), 2)
        self.assertEqual(mm.project_minutes(g, nyk), 27.0)
        # Traded but not yet played for the new team: the caller names it.
        self.assertEqual(mm.missed_recent(old, nyk, current_team="NYK"), 3)
        self.assertEqual(mm.project_minutes(old, nyk, current_team="NYK"), 27.0)

    def test_traded_player_zero_minute_newest_game_sets_team(self):
        old = [dict(g, team="BOS") for g in games([30] * 5, start=19)]  # Dec 15-19
        g = [dict(games([0])[0], team="NYK")] + old  # Dec 20: on the NYK sheet, 0 minutes
        self.assertEqual(mm.project_minutes(g, {"2026-12-18", "2026-12-19", "2026-12-20"}), 27.0)

    def test_calibration_and_fit(self):
        self.assertEqual(mm.project_minutes(games([30] * 5), calibration=0.9), 27.0)
        self.assertEqual(mm.fit_calibration([(30, 27), (20, 18)]), 0.9)
        self.assertIsNone(mm.fit_calibration([]))
        self.assertIsNone(mm.project_minutes([]))


if __name__ == "__main__":
    unittest.main()
