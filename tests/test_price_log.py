"""Price log and closing line value: ESPN snapshots, the close, CLV, the tracker, the benchmark."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import _path  # noqa: F401
import bet_tracker as bt
import price_log as pl

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


def event(eid, home, away, tip, state="pre", home_ml="-150", away_ml="+130", details=None, ou=224.5,
          layout="team"):
    odds = {"provider": {"name": "DraftKings"}, "details": details or f"{home} -3.5", "overUnder": ou}
    if layout == "team":
        odds.update({"homeTeamOdds": {"moneyLine": home_ml}, "awayTeamOdds": {"moneyLine": away_ml}})
    else:
        odds["moneyline"] = {"home": {"close": {"odds": home_ml}}, "away": {"close": {"odds": away_ml}}}
    return {"id": eid, "date": tip, "status": {"type": {"state": state}},
            "competitions": [{"competitors": [{"homeAway": "home", "team": {"abbreviation": home}},
                                              {"homeAway": "away", "team": {"abbreviation": away}}],
                              "odds": [odds]}]}


def snap(home, away, home_ml, away_ml, captured, tip="2026-12-28T00:30:00+00:00"):
    return {"home": home, "away": away, "home_ml": home_ml, "away_ml": away_ml, "captured_at": captured, "tip_time": tip}


class SnapshotTests(unittest.TestCase):
    def test_parse_keeps_only_games_espn_shows_not_started(self):
        payload = {"events": [
            event("1", "BOS", "MIA", "2026-12-28T00:30Z"),
            event("2", "LAL", "PHI", "2026-12-28T03:30Z", layout="block", home_ml="-120", away_ml="+100"),
            event("3", "NYK", "SAS", "2026-12-27T20:00Z", state="in"),          # under way
            event("4", "MIN", "OKC", "2026-12-27T23:25Z"),                       # running late: still pre
        ]}
        rows = pl.parse_snapshot(payload, "2026-12-27T23:30:00+00:00")
        self.assertEqual([r["event_id"] for r in rows], ["1", "2", "4"])
        self.assertEqual(rows[2]["minutes_to_tip"], -5.0)
        self.assertEqual(rows[0]["espn_state"], "pre")
        self.assertEqual(pl.started_event_ids(payload), {"3"})
        bos, lal = rows[0], rows[1]
        self.assertEqual((bos["home_ml"], bos["away_ml"], bos["home_spread"], bos["total"]), (-150, 130, 3.5, 224.5))
        self.assertEqual(bos["book"], "DraftKings")
        self.assertEqual(bos["minutes_to_tip"], 60.0)
        # 03:30 UTC on Dec 28 is 10:30 PM Eastern on Dec 27, the NBA's game date.
        self.assertEqual(lal["game_date"], "2026-12-27")
        self.assertEqual((lal["home_ml"], lal["away_ml"]), (-120, 100))

    def test_no_vig(self):
        ph, pa = pl.no_vig(-110, -110)
        self.assertAlmostEqual(ph, 0.5)
        ph, pa = pl.no_vig(-150, 130)
        self.assertAlmostEqual(ph + pa, 1.0)
        self.assertGreater(ph, 0.55)
        self.assertIsNone(pl.no_vig(None, 130))


class CaptureTests(unittest.TestCase):
    def test_open_then_snapshot_then_close_on_start(self):
        pre = {"events": [event("1", "BOS", "MIA", "2026-12-28T00:30Z"), event("2", "LAL", "PHI", "2026-12-28T03:30Z")]}
        rows, closes = pl.plan_capture(pre, [], "2026-12-27T18:00:00+00:00")
        self.assertEqual([r["snapshot_type"] for r in rows], ["open", "open"])
        self.assertEqual(closes, [])

        saved = [{"id": 10, "event_id": "1", "captured_at": "2026-12-27T18:00:00+00:00", "snapshot_type": "open"},
                 {"id": 11, "event_id": "1", "captured_at": "2026-12-28T00:28:00+00:00", "snapshot_type": "snapshot"},
                 {"id": 12, "event_id": "2", "captured_at": "2026-12-27T18:00:00+00:00", "snapshot_type": "open"}]
        # 00:38: BOS-MIA tipped 8 minutes late and is now under way; LAL-PHI is still to come.
        live = {"events": [event("1", "BOS", "MIA", "2026-12-28T00:30Z", state="in"),
                           event("2", "LAL", "PHI", "2026-12-28T03:30Z")]}
        rows, closes = pl.plan_capture(live, saved, "2026-12-28T00:38:00+00:00")
        self.assertEqual([(r["event_id"], r["snapshot_type"]) for r in rows], [("2", "snapshot")])
        self.assertEqual(closes, [{"id": 11, "start_seen_at": "2026-12-28T00:38:00+00:00"}])

        # Once a close is marked, later runs leave it alone.
        saved[1]["snapshot_type"] = "close"
        _, closes = pl.plan_capture(live, saved, "2026-12-28T00:48:00+00:00")
        self.assertEqual(closes, [])
        # A game first seen after it started has no price to close.
        _, closes = pl.plan_capture({"events": [event("9", "DEN", "UTA", "2026-12-28T02:00Z", state="post")]},
                                    saved, "2026-12-28T05:00:00+00:00")
        self.assertEqual(closes, [])


class CloseTests(unittest.TestCase):
    SNAPS = [
        snap("BOS", "MIA", -150, 130, "2026-12-27T18:00:00+00:00"),
        snap("BOS", "MIA", -170, 145, "2026-12-28T00:20:00+00:00"),   # last before tip: the close
        snap("BOS", "MIA", -200, 170, "2026-12-28T00:45:00+00:00"),   # after tip: ignored
        snap("LAL", "PHI", -120, 100, "2026-12-28T00:25:00+00:00"),
    ]

    def test_close_is_last_snapshot_before_tip(self):
        c = pl.closing_snapshot(self.SNAPS, "BOS", "MIA")
        self.assertEqual((c["home_ml"], c["minutes_before_tip"]), (-170, 10.0))
        self.assertIsNone(pl.closing_snapshot(self.SNAPS, "DEN", "UTA"))

    def test_clv_for_each_side(self):
        close = pl.closing_snapshot(self.SNAPS, "BOS", "MIA")
        fair_home, fair_away = pl.no_vig(-170, 145)
        home = pl.leg_clv({"home": "BOS", "away": "MIA", "pick": "BOS", "book_odds": -150}, close)
        self.assertEqual(home["close_odds"], -170)
        self.assertAlmostEqual(home["clv"], round((1 + 100 / 150) * fair_home - 1, 4))
        self.assertGreater(home["clv"], 0)  # we got -150 on a team that closed -170
        away = pl.leg_clv({"home": "BOS", "away": "MIA", "pick": "MIA", "book_odds": 130}, close)
        self.assertEqual(away["close_odds"], 145)
        self.assertAlmostEqual(away["clv"], round(2.3 * fair_away - 1, 4))
        self.assertLess(away["clv"], 0)

    def test_marked_close_wins_and_late_tip_counts(self):
        snaps = [
            snap("BOS", "MIA", -150, 130, "2026-12-28T00:20:00+00:00"),
            # Captured 5 minutes after the listed start, while ESPN still showed the game as not started.
            {**snap("BOS", "MIA", -165, 140, "2026-12-28T00:35:00+00:00"), "snapshot_type": "close"},
        ]
        c = pl.closing_snapshot(snaps, "BOS", "MIA")
        self.assertEqual((c["home_ml"], c["minutes_before_tip"]), (-165, -5.0))
        res = pl.leg_clv({"home": "BOS", "away": "MIA", "pick": "BOS", "book_odds": -150}, c)
        self.assertEqual(res["close_odds"], -165)
        self.assertEqual(pl.summarize_clv([{"clv": res["clv"], "kind": "game", "status": "won",
                                            "legs": [res]}])["close_within_15"], 1.0)

    def test_stale_close_is_not_graded(self):
        old = [snap("BOS", "MIA", -150, 130, "2026-12-27T22:00:00+00:00")]  # 2.5 hours before tip
        leg = {"home": "BOS", "away": "MIA", "pick": "BOS", "book_odds": -150}
        self.assertIsNone(pl.leg_clv(leg, pl.closing_snapshot(old, "BOS", "MIA")))
        self.assertIsNone(pl.leg_clv({**leg, "book_odds": None}, pl.closing_snapshot(self.SNAPS, "BOS", "MIA")))

    def test_clv_update_and_summary(self):
        bet = {"kind": "game", "status": "won", "legs": [{"kind": "game", "home": "BOS", "away": "MIA", "pick": "BOS",
                                                          "book_odds": -150, "result": "won"}]}
        upd = bt.clv_update(bet, self.SNAPS)
        self.assertEqual(upd["close_odds"], -170)
        self.assertEqual(upd["legs"][0]["result"], "won")  # grading kept
        self.assertEqual(upd["legs"][0]["close_minutes_before_tip"], 10.0)
        self.assertIsNone(bt.clv_update({**bet, "kind": "parlay"}, self.SNAPS))
        self.assertIsNone(bt.clv_update({**bet, "status": "void"}, self.SNAPS))

        graded = {**bet, **upd}
        no_close = {**bet, "clv": None}
        s = pl.summarize_clv([graded, no_close])
        self.assertEqual((s["n"], s["beat_close_rate"], s["coverage"], s["close_within_15"]), (1, 1.0, 0.5, 1.0))
        self.assertEqual(s["avg_clv"], upd["clv"])
        self.assertEqual(pl.summarize_clv([])["avg_clv"], None)

        doc = bt.build_history([{**graded, "id": 1, "bet_date": "2026-12-27", "mode": "paper", "stake": 10,
                                 "label": "BOS to win (-150)", "profit": 6.67}])
        self.assertEqual(doc["paper"]["clv"]["n"], 1)
        self.assertEqual(doc["bets"][0]["close_odds"], -170)
        self.assertEqual(doc["settings"]["clv_goal"], 0.015)


@unittest.skipUnless(NODE, "node not installed")
class TrackerPageTests(unittest.TestCase):
    def test_clv_shows_on_tracker(self):
        bet = {"id": 1, "bet_date": "2026-12-27", "kind": "game", "mode": "paper", "stake": 10, "label": "BOS to win (-150)",
               "status": "won", "profit": 6.67, "payout": 16.67, "model_prob": 0.65, "book_prob": 0.6, "edge": 0.05,
               "book_odds": -150, "odds_estimated": False,
               "legs": [{"kind": "game", "label": "BOS to beat MIA", "matchup": "MIA @ BOS", "home": "BOS", "away": "MIA",
                         "pick": "BOS", "book_odds": -150, "model_prob": 0.65, "result": "won"}]}
        bet.update(bt.clv_update(bet, CloseTests.SNAPS))
        doc = bt.build_history([bet, {**bet, "id": 2, "clv": None, "close_odds": None, "close_prob": None}])
        script = ("const T=require(process.argv[1]);const el={innerHTML:''};"
                  "T.render(el, JSON.parse(process.argv[2]), null);process.stdout.write(el.innerHTML);")
        html = subprocess.run([NODE, "-e", script, str(ROOT / "tracker.js"), json.dumps(doc, default=str)],
                              capture_output=True, text=True, check=True).stdout
        for text in ("Did we beat the closing line?", "Average CLV", "-170", "1 of 250", "<th>CLV</th>"):
            self.assertIn(text, html)
        for bad in ("undefined", "NaN", "null%"):
            self.assertNotIn(bad, html)


@unittest.skipUnless(NODE, "node not installed")
class CaptureTimerTests(unittest.TestCase):
    def test_worker_dispatches_the_capture_workflow(self):
        worker = (ROOT / "cloudflare" / "capture-timer" / "worker.js").as_uri()
        script = f"""
import {{ startCapture }} from '{worker}';
const calls = [];
const ok = async (url, init) => {{ calls.push([url, init]); return {{ status: 204, text: async () => '' }}; }};
await startCapture({{ GITHUB_TOKEN: 't0k' }}, ok);
const bad = async () => ({{ status: 401, text: async () => 'Bad credentials' }});
let err = '';
try {{ await startCapture({{ GITHUB_TOKEN: 'x' }}, bad); }} catch (e) {{ err = e.message; }}
let missing = '';
try {{ await startCapture({{}}, ok); }} catch (e) {{ missing = e.message; }}
console.log(JSON.stringify({{ url: calls[0][0], auth: calls[0][1].headers.Authorization, body: calls[0][1].body, err, missing }}));
"""
        out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
        res = json.loads(out.stdout)
        self.assertTrue(res["url"].endswith("/repos/Nomadwill78/nba-game-predictor/actions/workflows/capture-odds.yml/dispatches"))
        self.assertEqual(res["auth"], "Bearer t0k")
        self.assertEqual(json.loads(res["body"]), {"ref": "main"})
        self.assertIn("401", res["err"])
        self.assertIn("GITHUB_TOKEN", res["missing"])


class BenchmarkTests(unittest.TestCase):
    def test_selftest(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("benchmark_market", ROOT / "scripts" / "benchmark_market.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.selftest()
        self.assertEqual(mod.benchmark([])["compared"], 0)


if __name__ == "__main__":
    unittest.main()
