// Bridge for scripts/paper_bets.py: reads {players, active} JSON on stdin and
// prints picks.js propPicks(players, active) as JSON, so the tracker's parlay
// legs are the same prop picks the site shows.
const path = require("path");
const P = require(path.join(__dirname, "..", "picks.js"));

let input = "";
process.stdin.on("data", c => { input += c; });
process.stdin.on("end", () => {
  const { players, active } = JSON.parse(input || "{}");
  const picks = P.propPicks(players || [], new Set(active || []));
  process.stdout.write(JSON.stringify(picks));
});
