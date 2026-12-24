import unittest
from datetime import datetime, timezone

from tests import _path  # noqa: F401
import fetch_nba_games as f

W = dict(f.DEFAULT_WEIGHTS)


class ProjectMarginTests(unittest.TestCase):
    def test_baseline(self):
        m, net_diff, rest_sign, inj = f.project_margin(5.0, -1.0, False, False, 0.0, W)
        self.assertEqual(net_diff, 6.0)
        self.assertEqual(rest_sign, 0)
        self.assertEqual(m, round(W["net_rating_weight"] * 6 + W["home_court_edge"], 1))
        self.assertEqual(inj, 0.0)

    def test_rest_direction(self):
        base = f.project_margin(0, 0, False, False, 0.0, W)[0]
        self.assertEqual(f.project_margin(0, 0, True, False, 0.0, W)[0], round(base - W["rest_penalty"], 1))   # home tired
        self.assertEqual(f.project_margin(0, 0, False, True, 0.0, W)[0], round(base + W["rest_penalty"], 1))   # away tired
        self.assertEqual(f.project_margin(0, 0, True, True, 0.0, W)[0], base)                    # cancels

    def test_injury_direction_and_cap(self):
        base = f.project_margin(0, 0, False, False, 0.0, W)[0]
        self.assertGreater(f.project_margin(0, 0, False, False, 20.0, W)[0], base)   # away hurt helps home
        self.assertLess(f.project_margin(0, 0, False, False, -20.0, W)[0], base)     # home hurt hurts home
        capped = f.project_margin(0, 0, False, False, 10_000.0, W)[3]
        self.assertEqual(capped, f.MAX_INJURY_ADJ)


class KeepPublishedTests(unittest.TestCase):
    def game(self, date, margin, home="NYK"):
        return {"date": date, "home": home, "away": "CLE", "proj_margin": margin}

    def test_started_game_keeps_the_published_pick(self):
        old, new = self.game("2026-12-25", 4.0), self.game("2026-12-25", 9.0)
        self.assertEqual(f.keep_published([new], [old], {("NYK", "CLE")}), [old])

    def test_unstarted_game_updates(self):
        old, new = self.game("2026-12-25", 4.0), self.game("2026-12-25", 9.0)
        self.assertEqual(f.keep_published([new], [old], set()), [new])

    def test_yesterdays_same_matchup_is_not_reused(self):
        old, new = self.game("2026-12-24", 4.0), self.game("2026-12-25", 9.0)
        self.assertEqual(f.keep_published([new], [old], {("NYK", "CLE")}), [new])

    def test_unknown_start_status_keeps_the_published_pick(self):
        old, new = self.game("2026-12-25", 4.0), self.game("2026-12-25", 9.0)
        self.assertEqual(f.keep_published([new], [old], None), [old])


class HelperTests(unittest.TestCase):
    def test_win_prob(self):
        self.assertEqual(f.home_win_prob(0), 0.5)
        self.assertGreater(f.home_win_prob(5), f.home_win_prob(1))
        self.assertAlmostEqual(f.home_win_prob(5) + f.home_win_prob(-5), 1.0, places=3)

    def test_game_date_is_us_eastern(self):
        # A late scheduled run (02:00 UTC) is still the previous evening in the US.
        self.assertEqual(f.nc.game_day(datetime(2026, 12, 23, 2, 0, tzinfo=timezone.utc)).strftime("%Y-%m-%d"), "2026-12-22")

    def test_blend(self):
        self.assertEqual(f.blend_net(4.0, None), 4.0)
        self.assertEqual(f.blend_net(4.0, 10.0, blend=0.5), 7.0)


if __name__ == "__main__":
    unittest.main()
