// Picks & parlays: turns the model's game margins and player projections into
// team picks, prop picks and suggested 2- to 6-pick parlays.
// Pure functions only, so they can be checked with node (see tests/test_picks_js.py).
(function (root) {
  "use strict";

  // Normal CDF (same approximation the page uses for win probability).
  function normCdf(z) {
    const t = 1 / (1 + 0.2316419 * Math.abs(z)), d = 0.3989423 * Math.exp(-z * z / 2);
    const p = d * t * (0.3193815 + t * (-0.3565638 + t * (1.781478 + t * (-1.821256 + t * 1.330274))));
    return z > 0 ? 1 - p : p;
  }

  // Probability -> fair American odds (no bookmaker margin).
  function fairAmericanOdds(p) {
    if (!(p > 0 && p < 1)) return null;
    return p >= 0.5 ? -Math.round((100 * p) / (1 - p)) : Math.round((100 * (1 - p)) / p);
  }
  function fmtOdds(o) { return o == null ? "-" : (o > 0 ? `+${o}` : `${o}`); }

  // Chance a book's American price implies, its cut included. null if no price.
  function impliedProb(odds) {
    const o = Number(odds);
    if (odds == null || !Number.isFinite(o) || o === 0) return null;
    return o > 0 ? 100 / (o + 100) : -o / (-o + 100);
  }

  function tier(p) {
    if (p >= 0.70) return "Strong";
    if (p >= 0.60) return "Solid";
    if (p >= 0.55) return "Lean";
    return "Toss-up";
  }

  // games: [{ away, home, margin (home, pts), market (home margin or null) }]
  function teamPicks(games) {
    return games.map((g, i) => {
      const homeFav = g.margin >= 0;
      const pick = homeFav ? g.home : g.away;
      const opp = homeFav ? g.away : g.home;
      const p = homeFav ? normCdf(g.margin / 14) : 1 - normCdf(g.margin / 14);
      let marketEdge = null;
      if (g.market != null && Number.isFinite(Number(g.market))) {
        // Positive = model likes the pick by more points than the market does.
        marketEdge = homeFav ? g.margin - Number(g.market) : Number(g.market) - g.margin;
      }
      // The book's price on the pick (moneyline), when the slate has one.
      const bookProb = impliedProb(homeFav ? g.homeMl : g.awayMl);
      return {
        kind: "team", gameKey: `${g.away}@${g.home}`, gameIdx: i, matchup: `${g.away} @ ${g.home}`,
        pick, opp, label: `${pick} to win`, detail: `by ${Math.abs(g.margin).toFixed(1)} vs ${opp}`,
        prob: p, tier: tier(p), marketEdge, bookProb
      };
    }).sort((a, b) => b.prob - a.prob);
  }

  // Milestones people actually bet on, per stat.
  const MILESTONES = { PTS: [10, 15, 20, 25, 30, 35], REB: [4, 6, 8, 10, 12], AST: [3, 4, 6, 8, 10] };
  const STAT_KEY = { PTS: "proj_pts", REB: "proj_reb", AST: "proj_ast" };
  const LAST5_KEY = { PTS: "last5_pts", REB: "last5_reb", AST: "last5_ast" };

  // Spread of a player's stat around the projection: a floor plus a share of
  // the projection, widened when the last five games swung a lot.
  function statSd(stat, proj, last5) {
    const floor = stat === "PTS" ? 3.5 : 1.6, share = stat === "PTS" ? 0.30 : 0.38;
    let sd = Math.max(floor, share * proj);
    if (Array.isArray(last5) && last5.length >= 3) {
      const m = last5.reduce((s, v) => s + v, 0) / last5.length;
      const v = last5.reduce((s, x) => s + (x - m) * (x - m), 0) / (last5.length - 1);
      sd = Math.max(sd, 0.75 * Math.sqrt(v));
    }
    return sd;
  }

  // players: rows from player_projections.json. activeGames: Set of "AWAY@HOME"
  // keys for today's games, so stale projections for other games are dropped.
  // Picks the highest milestone the model gives at least minProb to.
  function propPicks(players, activeGames, opts) {
    const minProb = (opts && opts.minProb) || 0.6, minMin = (opts && opts.minMinutes) || 24;
    // A leg priced by the book only needs to beat the book's price and be more likely than not.
    const minPricedProb = (opts && opts.minPricedProb) || 0.5;
    const out = [];
    (players || []).forEach(pl => {
      const key = (pl.matchup || "").replace(/\s/g, "");
      if (activeGames && !activeGames.has(key)) return;
      if ((pl.proj_min ?? pl.base_min ?? 0) < minMin) return;
      Object.keys(MILESTONES).forEach(stat => {
        const proj = Number(pl[STAT_KEY[stat]]);
        if (!Number.isFinite(proj) || proj <= 0) return;
        const sd = statSd(stat, proj, pl[LAST5_KEY[stat]]);
        let best = null;
        MILESTONES[stat].forEach(m => {
          // P(stat >= m), continuity-corrected for whole-number stats.
          const p = 1 - normCdf((m - 0.5 - proj) / sd);
          if (p >= minProb && (!best || m > best.m)) best = { m, p };
        });
        // A real book line for this stat (book_props from the odds feed):
        // { PTS: { line: 22.5, over: -115 } } is "23+ PTS" at -115. When the
        // model beats the book's over price, that priced leg replaces the
        // unpriced milestone, since only a priced leg can pass the value rule.
        const bp = pl.book_props && pl.book_props[stat];
        const line = bp ? Number(bp.line) : NaN;
        if (bp && bp.over != null && Number.isFinite(line) && line % 1 !== 0) {
          const pOver = 1 - normCdf((line - proj) / sd), bookProb = impliedProb(bp.over);
          if (bookProb != null && pOver >= minPricedProb && pOver > bookProb) {
            const m = Math.ceil(line);
            out.push({
              kind: "prop", gameKey: key, matchup: pl.matchup, player: pl.player, team: pl.team, stat,
              label: `${pl.player} ${m}+ ${stat}`, detail: `projects ${proj.toFixed(1)}, book line ${line}`,
              milestone: m, proj, prob: pOver, tier: tier(pOver), book_odds: Number(bp.over), bookProb, value: true
            });
            return;
          }
        }
        if (best) out.push({
          kind: "prop", gameKey: key, matchup: pl.matchup, player: pl.player, team: pl.team, stat,
          label: `${pl.player} ${best.m}+ ${stat}`, detail: `projects ${proj.toFixed(1)}`,
          milestone: best.m, proj, prob: best.p, tier: tier(best.p), book_odds: null, bookProb: null
        });
      });
    });
    // Keep each player's single best leg so one player can't fill a parlay.
    // A leg with value against a real price comes before an unpriced one.
    const byPlayer = new Map();
    out.forEach(x => {
      const cur = byPlayer.get(x.player);
      const score = (x.value ? 10 : 0) + x.prob * Math.log(1 + x.milestone);
      if (!cur || score > cur.score) byPlayer.set(x.player, { ...x, score });
    });
    return [...byPlayer.values()].sort((a, b) => b.prob - a.prob);
  }

  function combos(arr, k, start, acc, outArr) {
    if (acc.length === k) { outArr.push(acc.slice()); return; }
    for (let i = start; i < arr.length; i++) { acc.push(arr[i]); combos(arr, k, i + 1, acc, outArr); acc.pop(); }
  }

  // Parlays mixing team and prop legs. One leg per game, because picks from
  // the same game move together and multiplying their chances would overstate
  // the parlay. Needs at least one team leg and one prop leg.
  function buildParlays(team, props, opts) {
    const sizes = (opts && opts.sizes) || [2, 3, 4, 5, 6], perSize = (opts && opts.perSize) || 3;
    const pool = [...team.filter(t => t.prob >= 0.55).slice(0, 8), ...props.slice(0, 12)];
    const result = {};
    sizes.forEach(k => {
      const all = [];
      combos(pool, k, 0, [], all);
      const ok = all.filter(legs => {
        const gamesUsed = new Set(legs.map(l => l.gameKey));
        if (gamesUsed.size !== legs.length) return false;
        return legs.some(l => l.kind === "team") && legs.some(l => l.kind === "prop");
      }).map(legs => {
        const prob = legs.reduce((p, l) => p * l.prob, 1);
        // Value check: only when the book prices every leg. The parlay's book
        // chance is the product of the legs' (the book multiplies the odds).
        const priced = legs.every(l => l.bookProb != null);
        const bookProb = priced ? legs.reduce((p, l) => p * l.bookProb, 1) : null;
        const edge = priced ? prob - bookProb : null;
        return { legs, prob, fairOdds: fairAmericanOdds(prob), bookProb, edge, value: priced ? edge > 0 : null };
      }).sort((a, b) => (b.value === true) - (a.value === true) || b.prob - a.prob);
      // Keep the list varied: skip a parlay that repeats all but one leg of
      // one already chosen.
      const chosen = [];
      for (const pl of ok) {
        if (chosen.length >= perSize) break;
        const keys = new Set(pl.legs.map(l => l.label));
        const tooClose = chosen.some(c => c.legs.filter(l => keys.has(l.label)).length >= k - 1);
        if (!tooClose) chosen.push(pl);
      }
      result[k] = chosen;
    });
    return result;
  }

  const api = { normCdf, fairAmericanOdds, fmtOdds, impliedProb, tier, teamPicks, propPicks, buildParlays, statSd };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.Picks = api;
})(typeof window !== "undefined" ? window : this);
