"""Free Odds API prop prices: quota guard, parsing and matching (offline)."""
import unittest
from datetime import date

from tests import _path  # noqa: F401
import odds_api as oa


def outcome(name, player, point, price):
    return {"name": name, "description": player, "point": point, "price": price}


PAYLOAD = {"bookmakers": [
    {"key": "betmgm", "markets": [{"key": "player_points", "outcomes": [
        outcome("Over", "Jalen Brunson", 27.5, -120), outcome("Under", "Jalen Brunson", 27.5, -110),
        outcome("Over", "OG Anunoby", 15.5, -115), outcome("Under", "OG Anunoby", 15.5, -115)]}]},
    {"key": "draftkings", "markets": [{"key": "player_points", "outcomes": [
        outcome("Over", "Jalen Brunson", 26.5, -105), outcome("Under", "Jalen Brunson", 26.5, -125)]}]},
]}


class QuotaGuardTests(unittest.TestCase):
    def test_paces_the_month_and_caps_the_day(self):
        # 31 days in December; on the 1st with the full quota: (500 - 50) // 31 = 14 a day.
        self.assertEqual(oa.credits_allowed(500, 0, date(2026, 12, 1)), 14)
        self.assertEqual(oa.credits_allowed(500, 10, date(2026, 12, 1)), 4)
        self.assertEqual(oa.credits_allowed(500, 14, date(2026, 12, 1)), 0)
        # Late in the month with plenty left: capped at 16 a day.
        self.assertEqual(oa.credits_allowed(400, 0, date(2026, 12, 31)), oa.MAX_CREDITS_PER_DAY)

    def test_never_spends_the_last_ten_percent(self):
        self.assertEqual(oa.credits_allowed(50, 0, date(2026, 12, 20)), 0)
        self.assertEqual(oa.credits_allowed(53, 0, date(2026, 12, 31)), 3)
        self.assertEqual(oa.credits_allowed(None, 0, date(2026, 12, 1)), 14)  # unknown: assume a fresh month


class ParseTests(unittest.TestCase):
    def test_prefers_draftkings_then_others(self):
        out = oa.parse_event_props(PAYLOAD)
        self.assertEqual(out["jalen brunson"]["PTS"],
                         {"line": 26.5, "book": "draftkings", "over": -105, "under": -125})
        self.assertEqual(out["og anunoby"]["PTS"]["book"], "betmgm")

    def test_empty_reply(self):
        self.assertEqual(oa.parse_event_props({}), {})

    def test_match_events_and_attach(self):
        names = {"New York Knicks": "NYK", "Boston Celtics": "BOS"}
        events = [{"id": "e1", "home_team": "New York Knicks", "away_team": "Boston Celtics"},
                  {"id": "e2", "home_team": "Boston Celtics", "away_team": "New York Knicks"}]
        self.assertEqual(oa.match_events(events, {("BOS", "NYK")}, names), {("BOS", "NYK"): "e1"})
        rows = [{"player": "Jalen Brunson", "matchup": "BOS @ NYK"},
                {"player": "Nobody", "matchup": "BOS @ NYK", "book_props": {"PTS": {}}}]
        n = oa.attach_prices(rows, {"BOS@NYK": oa.parse_event_props(PAYLOAD)})
        self.assertEqual(n, 1)
        self.assertEqual(rows[0]["book_props"]["PTS"]["line"], 26.5)
        self.assertNotIn("book_props", rows[1])  # stale price removed

    def test_no_key_means_no_calls(self):
        import os
        old = os.environ.pop("ODDS_API_KEY", None)
        try:
            self.assertIsNone(oa.api_key())
        finally:
            if old is not None:
                os.environ["ODDS_API_KEY"] = old


if __name__ == "__main__":
    unittest.main()
