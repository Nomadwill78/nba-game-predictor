// Prints today's team picks, prop picks and parlays from games_today.json and
// player_projections.json, using the same picks.js the site uses.
// Usage: node scripts/print_picks.js   (run from the repo root)
const fs = require("fs");
const path = require("path");
const P = require(path.join(__dirname, "..", "picks.js"));

const root = path.join(__dirname, "..");
const games = JSON.parse(fs.readFileSync(path.join(root, "games_today.json"), "utf8"));
const proj = JSON.parse(fs.readFileSync(path.join(root, "player_projections.json"), "utf8"));
const pct = p => `${Math.round(p * 100)}%`;

const team = P.teamPicks(games.map(g => ({ away: g.away, home: g.home, margin: Number(g.proj_margin), market: g.market_margin })));
const active = new Set(games.map(g => `${g.away}@${g.home}`));
const props = P.propPicks(proj.projections, active);
const parlays = P.buildParlays(team, props);

console.log(`Games: ${games.length} (date ${games[0] ? games[0].date : "-"}); projections updated ${proj.updated_at}, ${proj.count} players`);
console.log("\nTEAM PICKS");
team.forEach(t => console.log(`  ${t.label} ${t.detail}  ${pct(t.prob)}  ${t.tier}${t.marketEdge == null ? "" : `  edge vs market ${t.marketEdge.toFixed(1)}`}`));
console.log("\nPROP PICKS (60%+)");
props.forEach(x => {
  const row = proj.projections.find(r => r.player === x.player) || {};
  console.log(`  ${x.label} (${x.team}, ${x.matchup}) ${x.detail}  ${pct(x.prob)}  ${row.inj_status ? "INJURY: " + row.inj_status : ""}`);
});
[2, 3].forEach(k => {
  console.log(`\n${k}-PICK PARLAYS`);
  (parlays[k] || []).forEach(pl => console.log(`  ${pl.legs.map(l => l.label).join(" + ")}  ${pct(pl.prob)}  fair ${P.fmtOdds(pl.fairOdds)}`));
});
const flagged = proj.projections.filter(r => r.inj_status && active.has((r.matchup || "").replace(/\s/g, "")));
console.log("\nINJURY TAGS (ESPN) on projected players:");
flagged.forEach(r => console.log(`  ${r.player} (${r.team}) ${r.inj_status}`));
