// Bet Tracker tab: shows bet_history.json (written by scripts/paper_bets.py and
// scripts/grade_bets.py). The page only reads it; bets are placed and graded
// by the scheduled jobs.
(function (root) {
  "use strict";

  function esc(v) { return String(v == null ? "" : v).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
  function money(v, sign) {
    if (v == null || !Number.isFinite(Number(v))) return "&mdash;";
    const n = Number(v), s = n < 0 ? "-" : (sign && n > 0 ? "+" : "");
    return `${s}$${Math.abs(n).toFixed(2)}`;
  }
  function pct(v, d) { return v == null ? "&mdash;" : `${(Number(v) * 100).toFixed(d || 0)}%`; }
  function odds(o) { return o == null ? "&mdash;" : (o > 0 ? `+${o}` : `${o}`); }
  function tone(v) { return v == null || Number(v) === 0 ? "" : (Number(v) > 0 ? "pos" : "neg"); }
  const RESULT = { won: ["Won", "pos"], lost: ["Lost", "neg"], void: ["Void", ""], pending: ["Waiting", "wait"] };
  const LEG_MARK = { won: "&#10003;", lost: "&#10007;", void: "&ndash;", pending: "&middot;" };

  function statCard(k, v, cls) { return `<div class="bt-stat"><div class="k">${k}</div><div class="v ${cls || ""}">${v}</div></div>`; }
  function record(r) { return `${r.won}-${r.lost}${r.void ? `-${r.void}` : ""}`; }

  function legsHtml(b) {
    return `<ul class="bt-legs">${(b.legs || []).map(l => `<li class="${(RESULT[l.result] || [])[1] || ""}"><span class="mark">${LEG_MARK[l.result] || "&middot;"}</span>${esc(l.label)} <span class="muted">(${esc(l.matchup)}, model ${pct(l.model_prob)})</span></li>`).join("")}</ul>`;
  }

  function betRow(b) {
    const [word, cls] = RESULT[b.status] || ["?", ""];
    const kind = b.kind === "game" ? "Game" : "Parlay";
    return `<tr>
      <td>${esc(String(b.bet_date).slice(5))}</td>
      <td class="wrap"><strong>${esc(b.label)}</strong>${b.mode === "real" ? ' <span class="badge solid">REAL</span>' : ""}${legsHtml(b)}</td>
      <td>${kind}</td>
      <td>${odds(b.book_odds)}${b.odds_estimated ? '<span class="muted"> est.</span>' : ""}</td>
      <td>${pct(b.model_prob)}</td>
      <td>${pct(b.book_prob)}</td>
      <td class="${tone(b.edge)}">${b.edge == null ? "&mdash;" : `${b.edge > 0 ? "+" : ""}${(b.edge * 100).toFixed(1)}`}</td>
      <td>${money(b.stake)}</td>
      <td class="${cls}">${word}</td>
      <td class="${tone(b.profit)}">${b.status === "pending" ? "&mdash;" : money(b.profit, true)}</td>
    </tr>`;
  }

  function calTable(rows, title) {
    const used = (rows || []).filter(r => r.n > 0);
    if (!used.length) return `<p class="empty-note">${title}: nothing graded yet.</p>`;
    return `<h3 class="bt-h3">${title}</h3><table><thead><tr><th>Model said</th><th>Picks</th><th>Model average</th><th>Actually hit</th></tr></thead><tbody>${used.map(r => `<tr><td>${esc(r.range)}</td><td>${r.n}</td><td>${pct(r.model_avg)}</td><td class="${r.hit_rate == null ? "" : (r.hit_rate + 0.05 < r.model_avg ? "neg" : "")}">${pct(r.hit_rate)}</td></tr>`).join("")}</tbody></table>`;
  }

  function modeBlock(s, settings, chart, title) {
    const t = s.totals, gv = s.game_vs_book, goal = gv.goal_bets;
    const level = (s.verdict && s.verdict.level) || "early";
    const verdictCls = level === "beating" ? "bt-verdict good" : level === "early" ? "bt-verdict" : "bt-verdict bad";
    const run = (s.daily || []).filter(d => d.staked > 0 || d.running !== 0);
    const chartSvg = chart && run.length ? chart([{ color: "#10b981", points: run.map(d => ({ x: d.date, y: d.running })) }], v => `$${v.toFixed(0)}`) : "";
    return `
      <div class="card">
        <div class="card-header"><h2>${title}</h2></div>
        <div class="${verdictCls}">${esc(s.verdict ? s.verdict.text : "")}</div>
        <div class="bt-stats">
          ${statCard("Profit or loss", money(t.profit, true), tone(t.profit))}
          ${statCard("Record (won-lost)", t.won + t.lost ? record(t) : "&mdash;")}
          ${statCard("Money bet so far", money(t.staked))}
          ${statCard("Return on money bet", t.roi == null ? "&mdash;" : `${t.roi > 0 ? "+" : ""}${(t.roi * 100).toFixed(1)}%`, tone(t.roi))}
          ${statCard("Game bets", `${s.game.won + s.game.lost ? record(s.game) : "&mdash;"} &middot; ${money(s.game.profit, true)}`, tone(s.game.profit))}
          ${statCard("Parlays", `${s.parlay.won + s.parlay.lost ? record(s.parlay) : "&mdash;"} &middot; ${money(s.parlay.profit, true)}`, tone(s.parlay.profit))}
          ${statCard("Waiting on results", t.pending)}
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h2>Model vs. the book (game bets)</h2></div>
        ${gv.n ? `<p class="bt-p">The book's prices said we'd win <strong>${pct(gv.book_expected)}</strong> of these bets. The model said <strong>${pct(gv.model_expected)}</strong>. We actually won <strong>${pct(gv.win_rate)}</strong> (${gv.n} graded).</p>
          <p class="bt-p">The goal before real money: win at least ${Math.round(settings.edge_goal * 100)} points more often than the book's prices expect, over ${settings.min_bets_for_read}+ bets.</p>
          <p class="bt-p">Bets where the model saw a ${Math.round(settings.edge_goal * 100)}+ point edge: <strong>${goal.won + goal.lost ? record(goal) : "none graded"}</strong>, ${money(goal.profit, true)}.</p>`
        : '<p class="empty-note">No game bets graded yet. The first results show up the morning after the first bet.</p>'}
        ${chartSvg ? `<div class="chart-box" style="margin-top:12px"><h3 class="bt-h3">Running profit or loss</h3>${chartSvg}</div>` : ""}
      </div>
      <div class="card">
        <div class="card-header"><h2>Does the model's confidence hold up?</h2></div>
        <p class="bt-p">If the model says 80%, those picks should hit about 80% of the time. Red means they hit at least 5 points less often than the model said.</p>
        ${calTable(s.calibration && s.calibration.game, "Game picks")}
        ${calTable(s.calibration && s.calibration.player, "Player picks (parlay legs)")}
      </div>`;
  }

  function render(el, h, chart) {
    if (!h || !h.paper) {
      el.innerHTML = '<div class="card"><p class="empty-note">No bets yet. The first practice bets are placed on the next game day.</p></div>';
      return;
    }
    const s = h.settings || { edge_goal: 0.05, min_bets_for_read: 30, stake: 10, parlay_book_cut: 0.25 };
    const bets = h.bets || [];
    const pending = bets.filter(b => b.status === "pending");
    const done = bets.filter(b => b.status !== "pending");
    const table = list => `<table><thead><tr><th>Date</th><th>Bet</th><th>Type</th><th>Odds</th><th>Model</th><th>Book</th><th>Edge (pts)</th><th>Stake</th><th>Result</th><th>Profit</th></tr></thead><tbody>${list.map(betRow).join("")}</tbody></table>`;
    el.innerHTML = `
      <div class="note">Practice bets only: no money is placed. Each game day the tracker puts $${Number(s.stake).toFixed(0)} on the game where the model beats the book's price by the most, and $${Number(s.stake).toFixed(0)} on a ${s.parlay_legs || 3}-player parlay from the model's top player picks.</div>
      ${modeBlock(h.paper, s, chart, "How the practice bets are doing")}
      ${h.real ? modeBlock(h.real, s, chart, "Real bets") : ""}
      <div class="card">
        <div class="card-header"><h2>Waiting on results</h2><span class="sub">Locked once its first game tips off</span></div>
        ${pending.length ? table(pending) : '<p class="empty-note">No open bets right now.</p>'}
      </div>
      <div class="card">
        <div class="card-header"><h2>Graded bets</h2></div>
        ${done.length ? table(done) : '<p class="empty-note">Nothing graded yet. Results are filled in each morning.</p>'}
        <p class="fine-print">Model = the model's chance the bet wins. Book = the chance the book's price implies, its cut included. Edge = model minus book, in percentage points. Game odds are DraftKings moneylines from ESPN. We don't have player prop prices yet, so parlay odds are estimates that assume the book keeps about ${Math.round((s.parlay_book_cut || 0.25) * 100)}% (marked "est."). A player who doesn't play voids that leg and the parlay pays on the rest.${h.generated_at ? ` Updated ${esc(h.generated_at.slice(0, 16).replace("T", " "))} UTC.` : ""}</p>
      </div>`;
  }

  async function load(el, chart) {
    try {
      const res = await fetch("./bet_history.json", { cache: "no-store" });
      if (!res.ok) throw new Error("none");
      render(el, await res.json(), chart);
    } catch { render(el, null, chart); }
  }

  const api = { render, load, money, pct, odds };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.BetTracker = api;
})(typeof window !== "undefined" ? window : this);
