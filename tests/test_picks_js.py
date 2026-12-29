"""Checks the browser picks/parlays module (picks.js) with node, when node is installed."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

SCRIPT = r"""
const P = require(process.argv[1]);
const games = [
  { away: "AAA", home: "BBB", margin: 8, market: 6 },
  { away: "CCC", home: "DDD", margin: -5, market: null },
  { away: "EEE", home: "FFF", margin: 1, market: null },
];
const players = [
  { matchup: "AAA @ BBB", player: "P1", team: "BBB", proj_min: 34, proj_pts: 26, proj_reb: 5, proj_ast: 4 },
  { matchup: "CCC @ DDD", player: "P2", team: "CCC", proj_min: 33, proj_pts: 19, proj_reb: 9, proj_ast: 2 },
  { matchup: "EEE @ FFF", player: "P3", team: "EEE", proj_min: 30, proj_pts: 14, proj_reb: 3, proj_ast: 7 },
  { matchup: "XXX @ YYY", player: "Stale", team: "XXX", proj_min: 36, proj_pts: 30 },
  { matchup: "AAA @ BBB", player: "Bench", team: "AAA", proj_min: 12, proj_pts: 6 },
];
const team = P.teamPicks(games);
const active = new Set(games.map(g => g.away + "@" + g.home));
const props = P.propPicks(players, active);
const parlays = P.buildParlays(team, props);
// A seven-game slate, enough to fill 4, 5 and 6-pick parlays.
const bigGames = [], bigPlayers = [];
for (let i = 0; i < 7; i++) {
  const away = "A" + i, home = "H" + i;
  bigGames.push({ away, home, margin: 4 + i, market: null });
  bigPlayers.push({ matchup: away + " @ " + home, player: "S" + i, team: home, proj_min: 34, proj_pts: 22 + i, proj_reb: 6, proj_ast: 5 });
}
const bigTeam = P.teamPicks(bigGames);
const bigProps = P.propPicks(bigPlayers, new Set(bigGames.map(g => g.away + "@" + g.home)));
const bigParlays = P.buildParlays(bigTeam, bigProps);
// Value check: the book prices every leg. Team picks at +200 (33%), the props'
// exact milestones at +150 (40%): every parlay beats the book. Then one with no price.
const pricedGames = games.map(g => ({ ...g, homeMl: 200, awayMl: 200 }));
const pricedPlayers = players.map(pl => {
  const x = props.find(q => q.player === pl.player);
  return x ? { ...pl, book_props: { [x.stat]: { line: x.milestone - 0.5, over: 150 } } } : pl;
});
// A real line away from the milestones: P1 projects 26, book line 21.5 at -110 -> "22+ PTS" priced.
const lineProps = P.propPicks([{ ...players[0], book_props: { PTS: { line: 21.5, over: -110 } } }], active);
const pTeam = P.teamPicks(pricedGames), pProps = P.propPicks(pricedPlayers, active);
const priced = P.buildParlays(pTeam, pProps);
const unpricedTeam = P.teamPicks(games.map(g => ({ ...g, homeMl: -5000, awayMl: -5000 })));
const dearPlayers = pricedPlayers.map(pl => pl.book_props
  ? { ...pl, book_props: Object.fromEntries(Object.entries(pl.book_props).map(([k, v]) => [k, { ...v, over: -900 }])) } : pl);
const dearProps = P.propPicks(dearPlayers, active);
const noValue = P.buildParlays(unpricedTeam, dearProps);
console.log(JSON.stringify({
  team, props, parlays, bigParlays, priced, noValue, pProps, dearProps, lineProps,
  implied: [P.impliedProb(-150), P.impliedProb(150), P.impliedProb(null)],
  odds: [P.fairAmericanOdds(0.5), P.fairAmericanOdds(0.25), P.fairAmericanOdds(0.8)],
}));
"""


@unittest.skipUnless(NODE, "node not installed")
class PicksJsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, str(ROOT / "picks.js")],
                             capture_output=True, text=True, check=True)
        cls.r = json.loads(out.stdout)

    def test_team_picks_pick_the_projected_winner(self):
        picks = {p["gameKey"]: p for p in self.r["team"]}
        self.assertEqual(picks["AAA@BBB"]["pick"], "BBB")
        self.assertEqual(picks["CCC@DDD"]["pick"], "CCC")
        self.assertAlmostEqual(picks["AAA@BBB"]["marketEdge"], 2.0)
        self.assertGreater(picks["AAA@BBB"]["prob"], picks["EEE@FFF"]["prob"])

    def test_props_skip_stale_games_and_bench_players(self):
        names = {p["player"] for p in self.r["props"]}
        self.assertNotIn("Stale", names)
        self.assertNotIn("Bench", names)
        self.assertTrue(all(p["prob"] >= 0.6 for p in self.r["props"]))
        self.assertEqual(len(names), len(self.r["props"]))  # one leg per player

    def test_parlays_mix_kinds_and_use_one_leg_per_game(self):
        for k in ("2", "3"):
            for pl in self.r["parlays"][k]:
                legs = pl["legs"]
                self.assertEqual(len(legs), int(k))
                self.assertEqual(len({l["gameKey"] for l in legs}), len(legs))
                kinds = {l["kind"] for l in legs}
                self.assertEqual(kinds, {"team", "prop"})
                product = 1.0
                for l in legs:
                    product *= l["prob"]
                self.assertAlmostEqual(pl["prob"], product)
        self.assertTrue(self.r["parlays"]["2"])

    def test_small_slate_cannot_fill_big_parlays(self):
        for k in ("4", "5", "6"):
            self.assertEqual(self.r["parlays"][k], [])

    def test_big_parlays_one_leg_per_game(self):
        for k in (2, 3, 4, 5, 6):
            lst = self.r["bigParlays"][str(k)]
            self.assertTrue(lst, f"no {k}-pick parlay")
            self.assertLessEqual(len(lst), 3)
            for pl in lst:
                legs = pl["legs"]
                self.assertEqual(len(legs), k)
                self.assertEqual(len({l["gameKey"] for l in legs}), k)
                self.assertEqual({l["kind"] for l in legs}, {"team", "prop"})
        # More picks, lower chance.
        best = [self.r["bigParlays"][str(k)][0]["prob"] for k in (2, 3, 4, 5, 6)]
        self.assertEqual(best, sorted(best, reverse=True))

    def test_site_shows_every_size(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8-sig")
        for k in (2, 3, 4, 5, 6):
            self.assertIn(f'id="parlays{k}"', html)
        self.assertIn("[2, 3, 4, 5, 6].forEach", html)

    def test_value_needs_every_leg_priced(self):
        for pl in self.r["parlays"]["2"]:  # no prices on the default slate
            self.assertIsNone(pl["value"])
            self.assertIsNone(pl["bookProb"])
        self.assertTrue(all(p["book_odds"] == 150 for p in self.r["pProps"]))
        for pl in self.r["priced"]["2"]:
            self.assertTrue(pl["value"])
            self.assertGreater(pl["edge"], 0)
        self.assertTrue(self.r["noValue"]["2"])
        for pl in self.r["noValue"]["2"]:  # team -5000 and props -900: the book's chance is above the model's
            self.assertIsNot(pl["value"], True)
        # A prop the book prices above the model falls back to the unpriced milestone.
        self.assertTrue(all(p["book_odds"] is None for p in self.r["dearProps"]))
        self.assertAlmostEqual(self.r["implied"][0], 0.6)
        self.assertAlmostEqual(self.r["implied"][1], 0.4)
        self.assertIsNone(self.r["implied"][2])

    def test_priced_line_becomes_the_leg(self):
        leg = self.r["lineProps"][0]
        self.assertEqual((leg["milestone"], leg["book_odds"], leg["stat"]), (22, -110, "PTS"))
        self.assertGreater(leg["prob"], leg["bookProb"])

    def test_fair_odds(self):
        self.assertEqual(self.r["odds"], [-100, 300, -400])


if __name__ == "__main__":
    unittest.main()
