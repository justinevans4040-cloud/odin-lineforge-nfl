"use strict";
(() => {
const $ = (s, r = document) => r.querySelector(s);
const TZ = "America/Los_Angeles";
const POLL_MS = 60000;
let sport = (location.hash.replace("#", "") === "nba") ? "nba" : "nfl";
let logos = { teams: { nfl: {}, nba: {} }, books: {}, sources: {} };
let openGames = new Set();
const qs = new URLSearchParams(location.search);
let openParam = qs.get("open"); // deep link: ?open=all or ?open=<game id>,<game id>
let celebrated = new Set(JSON.parse(sessionStorage.getItem("odinCelebrated") || "[]"));
let lastData = {};
let timer = null;
let scrollTo = null;

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const am = (p) => (p === null || p === undefined) ? "—" : (p > 0 ? `+${p}` : `${p}`);
const pct = (x, d = 1) => (x === null || x === undefined) ? "—" : `${(x * 100).toFixed(d)}%`;
const pctRaw = (x, d = 1) => (x === null || x === undefined) ? "—" : `${Number(x).toFixed(d)}%`;
const spct = (x, d = 1) => (x === null || x === undefined) ? "—" : `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(d)}%`;
const sline = (l) => (l === null || l === undefined) ? "" : (l > 0 ? `+${l}` : l === 0 ? "PK" : `${l}`);
const num = (x, d = 1) => (x === null || x === undefined) ? "—" : Number(x).toFixed(d);
const money = (x) => (x === null || x === undefined) ? "—" : `$${Number(x).toFixed(2)}`;
function pt(ts, withDay = true) {
  if (!ts) return "—";
  const s = String(ts); const d = new Date(/T\d\d:\d\dZ$/.test(s) ? s.replace(/Z$/, ":00Z") : s);
  if (isNaN(d)) return String(ts);
  const o = { timeZone: TZ, hour: "numeric", minute: "2-digit" };
  if (withDay) Object.assign(o, { weekday: "short", month: "short", day: "numeric" });
  return d.toLocaleString("en-US", o) + " PT";
}
function ago(ts) {
  const d = new Date(ts); if (isNaN(d)) return "";
  const m = Math.round((Date.now() - d) / 60000);
  if (m < 1) return "just now"; if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60); return `${h} h ${m % 60} min ago`;
}
function teamLogo(lg, abbr, cls = "logo-team") {
  const k = String(abbr || "").toLowerCase();
  const key = lg === "nfl" && k === "was" ? "wsh" : k;
  const ent = (logos.teams[lg] || {})[key];
  if (ent && ent.file) return `<img class="${cls}" src="${ent.file}" alt="${esc(abbr)}" loading="lazy" onerror="this.outerHTML='<span class=&quot;tbadge&quot;>${esc(abbr)}</span>'">`;
  return `<span class="tbadge">${esc(abbr)}</span>`;
}
function initials(n) { return esc(String(n || "?").replace(/[^A-Za-z0-9 ]/g, "").split(/\s+/).map((w) => w[0]).join("").slice(0, 3).toUpperCase()); }
function brandImg(group, key, name) {
  const ent = (logos[group] || {})[key];
  if (ent && ent.file) return `<img src="${ent.file}" alt="" loading="lazy" onerror="this.outerHTML='<span class=&quot;bb&quot;>${initials(name)}</span>'">`;
  return `<span class="bb">${initials(name)}</span>`;
}
const bookChip = (b) => b ? `<span class="bookchip" title="${esc(b.raw)}${b.feed ? " via " + esc(b.feed) : ""}">${brandImg("books", b.key, b.name)}${esc(b.name)}${b.exchange ? '<span class="ex">exchange</span>' : ""}</span>` : "";
const acts = (key, big) => key ? `<div class="acts ${big ? "big" : ""}"><button class="btn add" data-add="${esc(key)}"><i>+</i> Slip</button><button class="btn ghost" data-calc="${esc(key)}">Calculator</button></div>` : "";
window.ODIN = { esc, am, pct, spct, sline, money, pt, teamLogo: (lg, abbr, cls) => teamLogo(lg, abbr, cls), bookChip };
const pickText = (p) => p.market_type === "h2h" ? `${p.selection} ML` : p.market_type === "spreads" ? `${p.selection} ${sline(p.line)}` : `${p.selection} ${p.line ?? ""}`;

function countUp(root) {
  root.querySelectorAll("[data-count]").forEach((el) => {
    const to = parseFloat(el.dataset.count); const fmt = el.dataset.fmt; const final = el.textContent;
    if (!isFinite(to) || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const t0 = performance.now(), dur = 1100;
    const f = (t) => {
      const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3), v = to * e;
      if (k >= 1) { el.textContent = final; return; }
      el.textContent = fmt === "pct" ? `${(v * 100).toFixed(1)}%` : fmt === "spct" ? `${v >= 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(1)}%` : fmt === "money" ? `$${v.toFixed(2)}` : final;
      requestAnimationFrame(f);
    };
    requestAnimationFrame(f);
    setTimeout(() => { el.textContent = final; }, dur + 150); // never leave an in-between number on screen
  });
  requestAnimationFrame(() => requestAnimationFrame(() => root.querySelectorAll("[data-w]").forEach((el) => { el.style.width = el.dataset.w; })));
}

function confetti() {
  const c = $("#fx"), ctx = c.getContext("2d"); if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  c.width = innerWidth * devicePixelRatio; c.height = innerHeight * devicePixelRatio; ctx.scale(devicePixelRatio, devicePixelRatio);
  const cols = ["#ffcf5a", "#ff9f1c", "#2fe39a", "#ffffff", "#5aa8ff"];
  const P = Array.from({ length: 140 }, () => ({ x: innerWidth / 2, y: innerHeight * 0.3, vx: (Math.random() - 0.5) * 14, vy: -Math.random() * 12 - 4, r: Math.random() * 5 + 2, c: cols[(Math.random() * cols.length) | 0], a: Math.random() * 6, life: 0 }));
  const step = () => {
    ctx.clearRect(0, 0, innerWidth, innerHeight); let alive = 0;
    for (const p of P) { p.life++; p.vy += 0.32; p.vx *= 0.99; p.x += p.vx; p.y += p.vy; p.a += 0.2; if (p.y < innerHeight + 20) alive++;
      ctx.save(); ctx.globalAlpha = Math.max(0, 1 - p.life / 140); ctx.translate(p.x, p.y); ctx.rotate(p.a); ctx.fillStyle = p.c; ctx.fillRect(-p.r, -p.r / 2, p.r * 2, p.r); ctx.restore(); }
    if (alive && P[0].life < 160) requestAnimationFrame(step); else ctx.clearRect(0, 0, innerWidth, innerHeight);
  };
  requestAnimationFrame(step);
}

/* ------------------------------------------------------------ NFL */
function nflBet(b) {
  const team = b.selection;
  return `<article class="bet" data-pick="${esc(b.decision_id)}" data-game="${esc(b.game_id)}">
    <span class="badge-clear">✦ CLEARS EVERY CHECK</span>
    ${teamLogo("nfl", team)}
    <div class="bet-main">
      <div class="bet-pick"><span data-f="pick">${esc(pickText(b))}</span><span class="price" data-f="price" data-v="${b.price_american}">${am(b.price_american)}</span></div>
      <div class="bet-meta">${bookChip(b.book)}<span>${esc(b.away)} @ ${esc(b.home)}</span><span>${pt(b.kickoff_at_utc)}</span></div>
      ${acts(b.leg_key, true)}
      <div class="meter"><div class="lbl"><span>ODIN <b data-f="odin" data-v="${b.odin_probability}" data-count="${b.odin_probability}" data-fmt="pct">${pct(b.odin_probability)}</b></span><span>Market (no-vig) <b data-f="mkt" data-v="${b.market_probability}">${pct(b.market_probability)}</b></span></div>
        <div class="bar"><i class="mk" data-w="${(b.market_probability * 100).toFixed(2)}%"></i><i class="od" data-w="${(b.odin_probability * 100).toFixed(2)}%"></i></div></div>
    </div>
    <div class="bet-nums">
      <div><div class="k">Edge</div><div class="v g" data-f="edge" data-v="${b.edge}" data-count="${b.edge}" data-fmt="spct">${spct(b.edge)}</div></div>
      <div><div class="k">EV</div><div class="v g" data-f="ev" data-v="${b.ev}" data-count="${b.ev}" data-fmt="spct">${spct(b.ev)}</div></div>
      <div><div class="k">Stake</div><div class="v s" data-f="stake" data-v="${b.stake}" data-count="${b.stake}" data-fmt="money">${money(b.stake)}</div></div>
    </div></article>`;
}
function nflLean(l) {
  const fails = l.gates.filter((g) => !g.ok);
  return `<div class="lean" data-pick="${esc(l.decision_id)}" data-game="${esc(l.game_id)}">${teamLogo("nfl", l.market_type === "totals" ? l.home : l.selection)}
    <div><div class="lp"><span data-f="pick">${esc(pickText(l))}</span><span class="price" data-f="price" data-v="${l.price_american}">${am(l.price_american)}</span> ${bookChip(l.book)}</div>
    <div class="why">${esc(l.away)} @ ${esc(l.home)} · engine ${esc(l.tier)} · ${fails.map((f) => `<span class="fail">✕ ${esc(f.name)}</span>: ${esc(f.why)}`).join(" · ")}</div></div>
    <div class="ln">ODIN <b data-f="odin" data-v="${l.odin_probability}">${pct(l.odin_probability)}</b> vs <b data-f="mkt" data-v="${l.market_probability}">${pct(l.market_probability)}</b> · edge <b data-f="edge" data-v="${l.edge}">${spct(l.edge)}</b> · EV <b data-f="ev" data-v="${l.ev}">${spct(l.ev)}</b> · no stake${l.started ? "" : acts(l.leg_key)}</div></div>`;
}

function nflGame(g, d) {
  const f = g.forecast || {}, mp = g.model_pick || {}, mk = g.market || {};
  const hs = (mk.spreads || {})[g.home], ml = mk.h2h || {}, ov = (mk.totals || {}).Over;
  const cleared = g.picks.some((p) => p.cleared);
  const leaning = !cleared && g.picks.length;
  const hp = f.home_win_probability;
  const fair = mp.fair_spread;
  const tags = (cleared ? '<span class="tag bet">BET</span>' : leaning ? '<span class="tag lean">LEAN</span>' : "") + (g.avoid ? '<span class="tag avoid">ENGINE AVOID</span>' : "") + (g.started ? '<span class="tag live">STARTED</span>' : "");
  return `<div class="game ${cleared ? "hot" : ""} ${openGames.has(g.game_id) ? "open" : ""}" data-game="${esc(g.game_id)}">
  <button class="grow" aria-expanded="${openGames.has(g.game_id)}">
    <div class="teams">${teamLogo("nfl", g.away)}${teamLogo("nfl", g.home)}<div class="names"><b>${esc(g.away)} @ ${esc(g.home)}</b><span>${pt(g.kickoff_at_utc)}</span>${tags ? `<span class="tags">${tags}</span>` : ""}</div></div>
    <div class="cell" data-f="mspread"><span class="k">Spread · ${esc(g.home)}</span>${hs ? `<span class="v" data-v="${hs.line}|${hs.price_american}">${sline(hs.line)} ${am(hs.price_american)}</span><span class="sm">${esc((hs.book || {}).name || hs.sportsbook)} · ${hs.book_count} books</span>` : "no line"}</div>
    <div class="cell" data-f="mml"><span class="k">Moneyline</span>${!ml[g.away] && !ml[g.home] ? "no line" : `<span class="v" data-v="${(ml[g.away] || {}).price_american}|${(ml[g.home] || {}).price_american}">${esc(g.away)} ${am((ml[g.away] || {}).price_american)} · ${esc(g.home)} ${am((ml[g.home] || {}).price_american)}</span><span class="sm">best prices</span>`}</div>
    <div class="cell mk-total" data-f="mtotal"><span class="k">Total</span>${ov ? `<span class="v" data-v="${ov.line}">${ov.line}</span><span class="sm">o ${am(ov.price_american)} · ${esc((ov.book || {}).name || ov.sportsbook)}</span>` : "no line"}</div>
    <div class="cell odin"><span class="k">ODIN fair · projected</span><span class="v" data-f="fair" data-v="${fair}">${esc(g.home)} ${fair > 0 ? "+" : ""}${num(fair)} · o/u ${num(mp.fair_total)}</span>
      <span class="sm" data-f="proj" data-v="${f.expected_away_score}|${f.expected_home_score}">${esc(g.away)} ${num(f.expected_away_score)} – ${num(f.expected_home_score)} ${esc(g.home)}</span>
      <div class="wp">${hp == null ? `<div class="wl" data-f="winp" data-v=""><span>—</span></div>` : `<div class="wbar"><i class="a" data-w="${((1 - hp) * 100).toFixed(2)}%"></i><i class="h" data-w="${(hp * 100).toFixed(2)}%"></i></div>
      <div class="wl" data-f="winp" data-v="${hp}"><span>${esc(g.away)} ${pct(1 - hp)}</span><span>${esc(g.home)} ${pct(hp)}</span></div>`}</div></div>
    <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9l6 6 6-6"/></svg>
  </button>
  <div class="gdetail">${openGames.has(g.game_id) ? nflDetail(g, d) : ""}</div></div>`;
}
function bookRow(list, label) {
  if (!list || !list.length) return "";
  const best = list.reduce((a, b) => {
    const dv = (p) => p > 0 ? p : -10000 / p; return (b.line === a.line ? dv(b.price) > dv(a.price) : false) ? b : a;
  }, list[0]);
  return `<div class="bsel">${esc(label)}</div><div class="booklist">${list.map((q) => `<div class="bk ${q === best ? "" : ""}">${brandImg("books", q.book.key, q.book.name)}<span class="n">${esc(q.book.name)}</span>${q.line !== null && q.line !== undefined ? `<span class="l">${sline(q.line)}</span>` : ""}<b>${am(q.price)}</b></div>`).join("")}</div>`;
}
function nflDetail(g, d) {
  const f = g.forecast || {}, mp = g.model_pick || {}, mk = g.market || {};
  const hs = (mk.spreads || {})[g.home];
  const rows = [];
  rows.push(`<tr><td>Home margin (${esc(g.home)})</td><td>${hs ? sline(-hs.line) : "—"}</td><td class="o">${f.expected_margin >= 0 ? "+" : ""}${num(f.expected_margin)}</td></tr>`);
  const ov = (mk.totals || {}).Over;
  rows.push(`<tr><td>Total points</td><td>${ov ? ov.line : "—"}</td><td class="o">${num(f.expected_total)}</td></tr>`);
  rows.push(`<tr><td>${esc(mp.selection)} win</td><td>—</td><td class="o">${pct(mp.win_probability)} (${am(mp.odin_odds)})</td></tr>`);
  const picks = g.picks.map((p) => `<div class="pickhead">${esc(pickText(p))} ${am(p.price_american)} ${bookChip(p.book)} · ODIN ${pct(p.odin_probability)} vs market ${pct(p.market_probability)} · edge ${spct(p.edge)} · EV ${spct(p.ev)}${p.cleared ? ` · stake ${money(p.stake)}` : ""}</div>
    <div class="gates">${p.gates.map((x) => `<div class="gate ${x.ok ? "ok" : "no"}"><span class="ic">${x.ok ? "✓" : "✕"}</span><span class="gn">${esc(x.name)}</span><span class="gw">${esc(x.why)}</span></div>`).join("")}</div>`).join("");
  const maxF = Math.max(0.01, ...g.factors.map((x) => Math.abs(x.points)));
  const fac = g.factors.map((x) => { const w = Math.abs(x.points) / maxF * 50; const pos = x.points >= 0;
    return `<div class="fac"><span class="t">${esc(x.label)}</span><span class="b"><i style="${pos ? "left:50%" : `left:${50 - w}%`};width:${w}%;background:${pos ? "var(--gold)" : "var(--blu)"}"></i></span><span class="n">${x.points >= 0 ? "+" : ""}${x.points.toFixed(2)}</span></div>`; }).join("");
  const inj = (t) => { const L = (g.injuries || {})[t] || []; return `<div class="inj"><b>${esc(t)}</b> ${g.injury_impact && g.injury_impact[t] != null ? `<span style="color:var(--dim)">impact ${Number(g.injury_impact[t]).toFixed(3)}</span>` : ""}<br>${L.length ? L.map((r) => `<span class="st ${esc(r.status)}">${esc(r.status)}</span>${esc(r.player)} <span style="color:var(--dim)">${esc(r.pos)}${r.injury ? " · " + esc(r.injury) : ""}</span>`).join("<br>") : '<span style="color:var(--dim)">No designations on the official report</span>'}</div>`; };
  const w = g.weather || {};
  const wx = w.source === "nws" ? `${w.temperature_f ?? "—"}°F · wind ${w.wind_mph ?? "—"} mph · precip ${w.precip_probability == null ? "—" : (w.precip_probability <= 1 ? Math.round(w.precip_probability * 100) : Math.round(w.precip_probability)) + "%"}${w.summary ? " · " + esc(w.summary) : ""} <span style="color:var(--dim)">(NWS hour ${pt(w.time, false)}, pulled ${pt(w.retrieved_at, false)})</span>`
    : w.source === "roof-closed" ? `Roof closed (${esc(w.roof)}) — weather not a factor` : `Not matched to this cycle's NWS pull${w.roof ? " · " + esc(w.roof) : ""}`;
  const nw = g.news || {};
  const books = g.books || {};
  return `<div class="dgrid">${builder(g.legs, "nfl", g)}
    <div class="box"><h4>Market vs ODIN</h4><table class="vs"><tr><th></th><th>Market</th><th>ODIN</th></tr>${rows.join("")}</table>
      <div class="kv" style="margin-top:10px"><span>Sportsbook quotes</span><span>${g.quote_count}</span><span>Rest</span><span>${esc(g.away)} ${g.away_rest ?? "—"}d · ${esc(g.home)} ${g.home_rest ?? "—"}d</span><span>Venue</span><span style="font-family:var(--font)">${esc(g.venue || "—")}</span><span>Surface</span><span>${esc(g.surface || "—")}${g.roof ? " · " + esc(g.roof) : ""}</span><span>Weather</span><span>${wx}</span></div></div>
    <div class="box"><h4>Why ODIN leans this way <small style="letter-spacing:0;text-transform:none;color:var(--dim)">core model factors, points toward ${esc(g.home)}</small></h4>${fac || '<span style="color:var(--dim)">No factor breakdown in this forecast</span>'}</div>
    <div class="box"><h4>Engine picks & checks</h4>${picks || '<span style="color:var(--dim)">The engine priced every market here and found no edge.</span>'}</div>
    <div class="box" style="grid-column:1/-1"><h4>Books compared <small style="letter-spacing:0;text-transform:none;color:var(--dim)">this report's odds pull · ${pt(d.report.odds_snapshot_at, false)}</small></h4>
      ${bookRow((books.spreads || {})[g.away], `Spread · ${g.away}`)}${bookRow((books.spreads || {})[g.home], `Spread · ${g.home}`)}
      ${bookRow((books.h2h || {})[g.away], `Moneyline · ${g.away}`)}${bookRow((books.h2h || {})[g.home], `Moneyline · ${g.home}`)}
      ${bookRow((books.totals || {}).Over, "Total · Over")}${bookRow((books.totals || {}).Under, "Total · Under")}</div>
    <div class="box"><h4>Injuries · NFL.com official report</h4>${inj(g.away)}<br>${inj(g.home)}</div>
    <div class="box"><h4>News the engine read <small style="letter-spacing:0;text-transform:none;color:var(--dim)">${esc(nw.source || "")} · ${nw.evidence_count ?? 0} items</small></h4>
      <div class="kv"><span>${esc(g.away)} availability</span><span>${nw.away_availability ?? "—"}</span><span>${esc(g.home)} availability</span><span>${nw.home_availability ?? "—"}</span></div>
      <ul class="news">${[...new Set([...(nw.away_headlines || []), ...(nw.home_headlines || [])])].map((h) => `<li>${esc(h)}</li>`).join("")}</ul></div>
  </div>`;
}
/* Bet builder: every market/line the engine priced for this game, at the best real book price. */
function builder(legs, lg, g) {
  if (!legs || !legs.length) return "";
  const FAMN = { h2h: "Moneyline", moneyline: "Moneyline", spreads: "Spread", spread: "Spread", totals: "Total", total: "Total" };
  const label = (l) => (l.market === "h2h" || l.market === "moneyline") ? `${l.selection} ML` : (l.market === "spreads" || l.market === "spread") ? `${l.selection} ${sline(l.line)}` : `${l.selection} ${l.line}`;
  const started = legs.some((l) => l.started);
  const bets = new Set(((lastData[lg] || {}).bets || []).map((b) => b.leg_key)), leans = new Set(((lastData[lg] || {}).leans || []).map((b) => b.leg_key));
  const lrow = (l) => `<div class="lrow ${bets.has(l.key) ? "isbet" : leans.has(l.key) ? "islean" : ""}">
      <span class="lsel">${(l.market === "totals" || l.market === "total") ? "" : teamLogo(lg, l.selection, "logo-mini")}<b>${esc(label(l))}</b>${bets.has(l.key) ? '<span class="ltag bet">BET</span>' : leans.has(l.key) ? '<span class="ltag lean">LEAN</span>' : ""}${l.sport === "nfl" && !l.calibrated ? '<span class="ltag unc">uncalibrated</span>' : ""}</span>
      <span class="lpx"><b>${am(l.price)}</b>${bookChip(l.book)}</span>
      <span class="lnum"><i>ODIN</i>${pct(l.odin_p)}</span><span class="lnum"><i>Mkt</i>${pct(l.market_p)}</span><span class="lnum ${l.ev >= 0 ? "g" : ""}"><i>EV</i>${l.ev == null ? "—" : spct(l.ev)}</span>
      <span class="lbtn">${started ? '<span class="ltag">started</span>' : `<button class="ic add" data-add="${esc(l.key)}" title="Add to parlay slip">+</button><button class="ic" data-calc="${esc(l.key)}" title="Open in calculator">=</button>`}</span></div>`;
  const fams = [...new Set(legs.map((l) => FAMN[l.market]))];
  const body = fams.map((f) => {
    const L = legs.filter((l) => FAMN[l.market] === f);
    const main = L.filter((l) => l.consensus !== false), alt = L.filter((l) => l.consensus === false);
    return `<div class="bfam"><div class="bfh">${esc(f)}</div>${main.map(lrow).join("")}${alt.length ? `<details class="alts"><summary>${alt.length} more line${alt.length > 1 ? "s" : ""} ODIN priced</summary>${alt.map(lrow).join("")}</details>` : ""}</div>`;
  }).join("");
  const note = lg === "nfl" ? `every line in this report's odds pull · ODIN = engine probability for that line${(lastData.nfl && lastData.nfl.report) ? " · " + pt(lastData.nfl.report.odds_snapshot_at, false) : ""}`
    : "consensus line · best real book price · ODIN = engine final probability";
  return `<div class="box builder" style="grid-column:1/-1"><h4>Build a bet <small style="letter-spacing:0;text-transform:none;color:var(--dim)">${esc(note)}</small></h4>${body}</div>`;
}
function renderNFL(d) {
  const bets = d.bets || [], leans = d.leans || [];
  $("#heroTitle").textContent = bets.length ? (bets.length === 1 ? "The Bet" : `The Bets · ${bets.length}`) : "No bet clears";
  $("#heroSub").innerHTML = bets.length
    ? `Week ${d.report.week} · every pick here passed the engine's ACTIONABLE tier, its calibration, verified inputs, fresh odds, and the proven-disagreement check. Stakes are the engine's own quarter-Kelly on a ${money(d.bankroll.current)} bankroll, capped at ${pct(d.bankroll.config ? d.bankroll.config.max_bet_percent : null, 0)}.`
    : `Week ${d.report.week} · nothing passed every check right now. The strongest leans are below with the reason each one stopped.`;
  $("#bets").innerHTML = bets.length ? bets.map(nflBet).join("") : `<div class="none"><h3>Nothing clears every check.</h3><p>ODIN won't force a bet. Check back after the next engine cycle at ${esc(shortSys((d.schedule || {}).next_trigger))}.</p></div>`;
  $("#leansWrap").style.display = leans.length ? "" : "none";
  $("#leans").innerHTML = leans.map(nflLean).join("");
  $("#slateTitle").innerHTML = `The Slate · Week ${d.report.week} <small>${d.games.length} games · ${pt(d.report.generated_at_utc)} report</small>`;
  $("#slate").innerHTML = d.games.map((g) => nflGame(g, d)).join("");
  const c = d.calibration || {};
  $("#method").innerHTML = `<b>Where these numbers come from.</b> ${esc(d.source)} · model ${esc(d.report.model_version)} · ${Number(d.report.simulations_per_game).toLocaleString()} simulations per game · learning ${d.report.learning_applied ? "applied" : "not applied"}.
    Calibration: ${esc(c.authoritative_field)} → validated for <b>${esc((c.validated_markets || []).join(", ") || "none")}</b>; cross-checked against the engine's active policy ${esc((c.db_active_policy || {}).policy_id || "—")} (${c.cross_check_ok ? "match" : "MISMATCH"}). Totals and parlays are not calibrated, so they never appear as bets.
    Proven-disagreement rule${d.evidence.version ? ` (evidence v${esc(d.evidence.version)}${d.evidence.history_span ? ", " + esc(d.evidence.history_span) : ""}, generated ${pt(d.evidence.generated_at)})` : ""}: ${(() => { const P = (d.evidence.buckets || []).filter((b) => b.proven);
      return P.length ? esc(P.map((b) => `${b.market} ${b.live_label} (${b.hist_n != null ? `history n=${b.hist_n} ROI ${spct(b.hist_roi)}; ` : ""}2026 ${b.live_record || "n=" + b.live_n}, ROI ${spct(b.live_roi)})`).join("; ")) + ". Not a guarantee."
        : "<b>no disagreement bucket is proven right now</b>, so no pick can clear every check."; })()}
    Stakes: ${esc(d.bankroll.stake_function || "unavailable")} with quarter Kelly, ${pct((d.bankroll.config || {}).max_bet_percent, 0)} cap, ${money((d.bankroll.config || {}).unit_size)} unit. Recommendations only.`;
  const fresh = d.freshness || {};
  setPulse(!fresh.stale, `Week ${d.report.week} · report ${pt(d.report.generated_at_utc, false)} · odds ${pt(d.report.odds_snapshot_at, false)} (${ago(d.report.odds_snapshot_at)}) · next cycle ${shortSys((d.schedule || {}).next_trigger)}`);
  renderStatus(d.sources, fresh.stale, d.refresh, (d.engine_service || {}).active);
  if (bets.length) { const fresh = bets.filter((b) => !celebrated.has(b.decision_id)); if (fresh.length) { confetti(); fresh.forEach((b) => celebrated.add(b.decision_id)); sessionStorage.setItem("odinCelebrated", JSON.stringify([...celebrated])); } }
}
const shortSys = (s) => { if (!s) return "—"; const m = String(s).match(/(\d\d):(\d\d):\d\d/); if (!m) return s; let h = +m[1]; const ap = h >= 12 ? "PM" : "AM"; h = h % 12 || 12; return `${h}:${m[2]} ${ap} PT`; };

/* ------------------------------------------------------------ NBA */
const NBA_MK = { spread: "Spread", total: "Total", moneyline: "Moneyline" };
function nbaLean(l) {
  const sideTeam = l.side === "HOME" ? l.home : l.side === "AWAY" ? l.away : l.side;
  const evs = l.ev_pct || {}; const ev = evs[l.side];
  const price = l.market === "moneyline" ? (l.side === "HOME" ? l.odds.home : l.odds.away) : l.market === "spread" ? (l.side === "HOME" ? l.odds.home : l.odds.away) : (l.side === "OVER" ? l.odds.over : l.odds.under);
  const lbl = l.market === "moneyline" ? `${sideTeam} ML` : l.market === "spread" ? `${sideTeam} ${sline(l.side === "HOME" ? l.line : -l.line)}` : `${l.side === "OVER" ? "Over" : "Under"} ${l.line}`;
  const bb = l.best && l.best.book_info;
  return `<div class="lean" data-nba="${esc(l.event_id)}|${esc(l.market)}">${teamLogo("nba", l.market === "total" ? l.home : sideTeam)}
    <div><div class="lp"><span data-f="pick">${esc(lbl)}</span><span class="price" data-f="price" data-v="${price}">${am(price)}</span> <span style="color:var(--dim);font-weight:500;font-size:12px">consensus</span> ${bb ? `· best ${am(l.best.odds)} ${bookChip(bb)}` : ""}</div>
    <div class="why">${esc(l.matchup)} · ${pt(l.commence_time)} · <span class="fail">✕ ${esc(l.status)}</span>: ${esc(l.reason)}</div></div>
    <div class="ln">${(() => { const flip = l.side === "AWAY" || l.side === "UNDER"; const f = (x) => x == null ? null : (flip ? 100 - x : x);
      const lab = l.market === "moneyline" ? `${sideTeam} win` : l.market === "spread" ? `${sideTeam} cover` : (l.side === "OVER" ? "over" : "under");
      return `${esc(lab)} · model <b data-f="lmodel" data-v="${f(l.probs.model)}">${pctRaw(f(l.probs.model))}</b> · market <b data-f="lmkt" data-v="${f(l.probs.market)}">${pctRaw(f(l.probs.market))}</b>`; })()} · engine EV <b data-f="ev" data-v="${ev}">${ev >= 0 ? "+" : ""}${ev}%</b> · stake <b>${money(l.stake)}</b>${l.started ? "" : acts(l.leg_key)}</div></div>`;
}
function nbaGame(g, d) {
  if (g.priced === false) return `<div class="game skipped" data-game="${esc(g.event_id)}"><div class="grow static">
    <div class="teams">${teamLogo("nba", g.away.logo)}${teamLogo("nba", g.home.logo)}<div class="names"><b>${esc(g.away.abbr)} @ ${esc(g.home.abbr)}</b><span>${pt(g.commence_time)}</span></div></div>
    <div class="cell" data-f="skip"><span class="k">Engine</span><span class="v">${g.completed ? "Final" : "Not priced"}</span><span class="sm">${esc(String(g.skip_reason || "").replace(/_/g, " "))}</span></div></div></div>`;
  const m = g.markets, sp = m.spread, ml = m.moneyline, to = m.total, pj = g.projection || {};
  const hp = ml.probs.final != null ? ml.probs.final / 100 : null;
  const tags = (Object.values(m).some((x) => x.pick && x.pick !== "PASS") ? '<span class="tag lean">LEAN</span>' : "") + (g.started ? '<span class="tag live">TIPPED OFF</span>' : "");
  return `<div class="game ${openGames.has(g.event_id) ? "open" : ""}" data-game="${esc(g.event_id)}">
  <button class="grow" aria-expanded="${openGames.has(g.event_id)}">
    <div class="teams">${teamLogo("nba", g.away.logo)}${teamLogo("nba", g.home.logo)}<div class="names"><b>${esc(g.away.abbr)} @ ${esc(g.home.abbr)}</b><span>${pt(g.commence_time)} · ${g.books} books</span>${tags ? `<span class="tags">${tags}</span>` : ""}</div></div>
    <div class="cell" data-f="mspread"><span class="k">Spread · ${esc(g.home.abbr)}</span><span class="v" data-v="${sp.line}|${sp.odds ? sp.odds.home : ""}">${sline(sp.line)} ${am(sp.odds && sp.odds.home)}</span><span class="sm">${sp.best_a ? "best " + am(sp.best_a.odds) + " " + esc(sp.best_a.book) : esc(sp.market_source || "")}</span></div>
    <div class="cell" data-f="mml"><span class="k">Moneyline</span><span class="v" data-v="${ml.odds ? ml.odds.away : ""}|${ml.odds ? ml.odds.home : ""}">${esc(g.away.abbr)} ${am(ml.odds && ml.odds.away)} · ${esc(g.home.abbr)} ${am(ml.odds && ml.odds.home)}</span><span class="sm">consensus</span></div>
    <div class="cell mk-total" data-f="mtotal"><span class="k">Total</span><span class="v" data-v="${to.line}">${to.line ?? "—"}</span><span class="sm">o ${am(to.odds && to.odds.over)} · u ${am(to.odds && to.odds.under)}</span></div>
    <div class="cell odin"><span class="k">ODIN projection</span><span class="v" data-f="proj" data-v="${pj.away_score}|${pj.home_score}">${esc(g.away.abbr)} ${num(pj.away_score)} – ${num(pj.home_score)} ${esc(g.home.abbr)}</span>
      <span class="sm">margin ${esc(g.home.abbr)} ${pj.home_margin >= 0 ? "+" : ""}${num(pj.home_margin)} · total ${num(pj.total)}</span>
      ${hp != null ? `<div class="wp"><div class="wbar"><i class="a" data-w="${((1 - hp) * 100).toFixed(2)}%"></i><i class="h" data-w="${(hp * 100).toFixed(2)}%"></i></div><div class="wl" data-f="winp" data-v="${ml.probs.final}"><span>${esc(g.away.abbr)} ${pctRaw(100 - ml.probs.final)}</span><span>${esc(g.home.abbr)} ${pctRaw(ml.probs.final)}</span></div></div>` : ""}</div>
    <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9l6 6 6-6"/></svg>
  </button>
  <div class="gdetail">${openGames.has(g.event_id) ? nbaDetail(g, d) : ""}</div></div>`;
}
function nbaDetail(g, d) {
  const rows = Object.entries(g.markets).map(([k, x]) => {
    const evs = Object.entries(x.ev_pct || {}).map(([s, v]) => `${s} ${v >= 0 ? "+" : ""}${v}%`).join(" · ");
    return `<tr><td>${NBA_MK[k]} <span style="color:var(--dim)">${esc(x.probs.side)}</span></td><td>${pctRaw(x.probs.model)}</td><td>${pctRaw(x.probs.market)}</td><td class="o">${pctRaw(x.probs.final)}</td><td>${esc(x.pick)}</td></tr><tr><td colspan="5" style="color:var(--dim);font-family:var(--font);font-size:11px;text-align:left">EV ${esc(evs)} · ${esc(x.market_source || "")}${x.books_at_line ? ` · ${x.books_at_line} books at line` : ""} · gate: ${x.gate ? (x.gate.actionable ? "open" : "closed — " + esc(x.gate.reason)) : "—"}</td></tr>`; }).join("");
  const pj = g.projection || {};
  const best = (x, a, b) => [x.best_a ? `${a} ${am(x.best_a.odds)} ${bookChip(x.best_a.book_info)}` : "", x.best_b ? `${b} ${am(x.best_b.odds)} ${bookChip(x.best_b.book_info)}` : ""].filter(Boolean).join("<br>");
  const inj = (side) => { const L = (g.injuries || {})[side] || []; const t = g[side]; return `<div class="inj"><b>${esc(t.abbr)}</b><br>${L.length ? L.map((r) => `<span class="st ${esc(r.status)}">${esc(r.status)}</span>${esc(r.player)} <span style="color:var(--dim)">${esc(r.tier || "")} · ${esc(r.source || "")}</span>`).join("<br>") : '<span style="color:var(--dim)">No injuries listed</span>'}</div>`; };
  const news = [...new Set([...((g.news || {}).away || []), ...((g.news || {}).home || [])])];
  return `<div class="dgrid">${builder(g.legs, "nba", g)}
    <div class="box" style="grid-column:1/-1"><h4>Model vs market <small style="letter-spacing:0;text-transform:none;color:var(--dim)">final = what the engine prices with; market weight 1.0 until the model earns a gate</small></h4>
      <table class="vs"><tr><th>Market</th><th>Model</th><th>Market</th><th>Final</th><th>Engine</th></tr>${rows}</table></div>
    <div class="box"><h4>Projection inputs</h4><div class="kv"><span>Projected</span><span>${esc(g.away.abbr)} ${num(pj.away_score)} – ${num(pj.home_score)} ${esc(g.home.abbr)}</span><span>Pace</span><span>${num(pj.pace)}</span>
      <span>Margin from ratings</span><span>${num(pj.margin_from_ratings, 2)}</span><span>Margin from injuries</span><span>${num(pj.margin_from_injuries, 2)}</span><span>Margin from news</span><span>${num(pj.margin_from_news, 2)}</span>
      <span>Net rating</span><span>${esc(g.away.abbr)} ${g.away.net_rtg ?? "—"} · ${esc(g.home.abbr)} ${g.home.net_rtg ?? "—"}</span><span>Rest (days)</span><span>${esc(g.away.abbr)} ${g.rest.away ?? "—"} · ${esc(g.home.abbr)} ${g.rest.home ?? "—"}</span>
      <span>Travel (mi)</span><span>${esc(g.away.abbr)} ${g.travel.away ?? "—"} · ${esc(g.home.abbr)} ${g.travel.home ?? "—"}</span></div></div>
    <div class="box"><h4>Best prices</h4><div style="font-size:13px;line-height:2">${best(g.markets.spread, `${g.home.abbr} ${sline(g.markets.spread.line)}`, `${g.away.abbr} ${sline(-g.markets.spread.line)}`)}<br>${best(g.markets.moneyline, `${g.home.abbr} ML`, `${g.away.abbr} ML`)}<br>${best(g.markets.total, `Over ${g.markets.total.line}`, `Under ${g.markets.total.line}`)}</div>
      <div style="margin-top:8px;font-size:11px;color:var(--dim)">${(g.book_names || []).map(esc).join(" · ")}</div></div>
    <div class="box"><h4>Injuries · ESPN</h4>${inj("away")}<br>${inj("home")}</div>
    <div class="box"><h4>Data freshness</h4><div class="kv"><span>Odds pulled</span><span>${pt((g.freshness || {}).odds_fetched_at, false)}</span><span>Odds feeds</span><span>${esc(Object.entries((g.freshness || {}).odds_feed_status || {}).map(([k, v]) => `${k} ${v}`).join(" · "))}</span><span>Injuries verified</span><span>${(g.freshness || {}).injuries_verified ? "yes" : "NO"}</span><span>Lineups</span><span style="font-family:var(--font)">${esc((g.freshness || {}).lineups || "")}</span></div></div>
    ${news.length ? `<div class="box"><h4>League news the engine read</h4><ul class="news">${news.map((h) => `<li>${esc(h)}</li>`).join("")}</ul></div>` : ""}
  </div>`;
}
function renderNBA(d) {
  const leans = d.leans || [];
  const gates = d.gates || {};
  $("#heroTitle").textContent = "No NBA bet clears";
  const health = (d.health || {}).ledger || {};
  const graded = (health.spread || {}).settled_predictions;
  $("#heroSub").innerHTML = `ODIN's NBA model has been graded on ${graded ?? "—"} games per market and it has not beaten the market yet, so every gate is closed and every stake is $0. ${leans.length ? "What the engine still flags is shown below as leans." : "The engine flags nothing on this slate."}`;
  $("#bets").innerHTML = `<div class="none"><h3>The NBA engine is holding.</h3><p>${Object.entries(gates).filter(([k]) => k !== "player_prop").map(([k, v]) => `<b>${esc(NBA_MK[k] || k)}</b>: ${esc(v.reason)}`).join("<br>")}</p></div>`;
  $("#leansWrap").style.display = leans.length ? "" : "none";
  $("#leans").innerHTML = leans.map(nbaLean).join("");
  $("#slateTitle").innerHTML = `The Slate · ${esc(String(d.dates).replace(/(\d{4})(\d\d)(\d\d)/, "$2/$3/$1"))} <small>${d.games.length} games · engine run ${pt(d.as_of)}</small>`;
  $("#slate").innerHTML = d.games.map((g) => nbaGame(g, d)).join("");
  $("#method").innerHTML = `<b>Where these numbers come from.</b> ODIN NBA engine files ${esc(d.files.picks)} and ${esc(d.files.slate)} · gates ${esc(d.gate_method || "")} (min ${d.min_settled_samples ?? "—"} settled) · neural net ${d.neural && d.neural.enabled ? "on" : "off: " + esc((d.neural || {}).reason || "")}. Stakes would be quarter Kelly capped at ${pct(d.bankroll.max_bankroll_pct, 0)} of ${money(d.bankroll.bankroll)}. Live scores are not shown because the engine only snapshots them at run time.`;
  const fr = d.freshness || {};
  setPulse(!fr.stale, `NBA · engine run ${pt(d.as_of, false)} (${ago(d.as_of)}) · ${d.priced_ok}/${(d.priced_ok || 0) + (d.priced_fail || 0)} games priced · next run ${shortSys(fr.next_run)}`);
  renderStatus(d.sources, fr.stale, fr.refresh, (fr.service || {}).ActiveState === "active");
}

/* ------------------------------------------------------------ chrome */
function setPulse(ok, text) { const p = $("#pulse"); p.className = "pulse " + (ok ? "fresh" : "stale"); $("#pulseText").textContent = text; }
function renderStatus(src, stale, refresh, running) {
  src = src || [];
  const bad = src.filter((s) => s.status !== "ok");
  const badSt = (s) => s.status === "down" || s.status === "stale" || s.status === "unknown";
  const news = src.filter((s) => s.role === "news");
  const hard = src.filter((s) => badSt(s) && s.role !== "news");
  if (news.length && news.every(badSt)) hard.push({ name: "every news source" });
  const soft = src.filter((s) => badSt(s) && s.role === "news" && !hard.includes(s));
  const st = $("#status"); st.classList.toggle("alarm", !!(stale || hard.length));
  let msg = stale ? `DATA STALE — ${refresh && refresh.requested ? "engine refresh requested" : refresh && refresh.reason === "cooldown" ? "refresh already requested, waiting on the engine" : running ? "engine is refreshing now" : "refresh pending"}` : hard.length ? `${hard.map((s) => s.name).join(", ")} ${hard.length > 1 ? "are" : "is"} down` : soft.length ? `${soft.map((s) => s.name).join(", ")} down · news still covered by ${news.filter((s) => !badSt(s)).map((s) => s.name).join(" + ")}` : bad.length ? `${bad.map((s) => s.name).join(", ")} partial` : "All sources live";
  $("#statusRow").innerHTML = src.map((s) => `<span class="src ${esc(s.status)}" title="${esc(s.name)} · ${esc(s.detail || "")}">${brandImg("sources", s.key === "espn_rosters" || s.key === "espn_news" ? "espn" : s.key, s.name)}<i></i>${esc(s.name)} <span style="opacity:.7">${pt(s.last_fetch, false)}</span></span>`).join("") + `<span class="status-msg ${stale || hard.length ? "bad" : ""}">${esc(msg)}</span>`;
  $("#statusDetail").innerHTML = src.map((s) => `<div class="sd">${brandImg("sources", s.key === "espn_rosters" || s.key === "espn_news" ? "espn" : s.key, s.name)}<div><b>${esc(s.name)}</b> <span class="d">${esc(s.role)} · ${esc(s.detail || "")}</span></div><span class="t ${s.status !== "ok" ? "bad" : ""}">${esc(s.status.toUpperCase())} · ${pt(s.last_fetch)}</span></div>`).join("");
}
$("#statusRow").addEventListener("click", () => { const s = $("#status"); s.classList.toggle("open"); $("#statusRow").setAttribute("aria-expanded", s.classList.contains("open")); });
document.addEventListener("click", (e) => {
  const b = e.target.closest(".grow"); if (!b || b.classList.contains("static")) return;
  const g = b.closest(".game"); const id = g.dataset.game;
  if (openGames.has(id)) openGames.delete(id); else openGames.add(id);
  g.classList.toggle("open"); b.setAttribute("aria-expanded", g.classList.contains("open"));
  const d = lastData[sport];
  if (g.classList.contains("open") && d) {
    const det = g.querySelector(".gdetail");
    if (sport === "nfl") det.innerHTML = nflDetail(d.games.find((x) => x.game_id === id), d);
    else det.innerHTML = nbaDetail(d.games.find((x) => String(x.event_id) === id), d);
  }
});
document.querySelectorAll(".toggle button").forEach((b) => b.addEventListener("click", () => { if (b.dataset.sport === sport) return; sport = b.dataset.sport; location.hash = sport; openGames.clear(); paintToggle(); load(true); }));
function paintToggle() { document.querySelectorAll(".toggle button").forEach((b) => b.classList.toggle("on", b.dataset.sport === sport)); $(".toggle").classList.toggle("nba", sport === "nba"); }

async function load(showSkeleton) {
  clearTimeout(timer);
  if (showSkeleton) { $("#bets").innerHTML = '<div class="skel"></div><div class="skel"></div>'; $("#leans").innerHTML = ""; $("#slate").innerHTML = '<div class="skel"></div><div class="skel"></div><div class="skel"></div>'; }
  const want = sport;
  try {
    const r = await fetch(`/api/${want}`, { cache: "no-store" }); const d = await r.json();
    if (want !== sport) return;
    if (!d.ok) throw new Error(d.error || `HTTP ${r.status}`);
    lastData[want] = d;
    if (openParam) { const ids = want === "nfl" ? d.games.map((g) => g.game_id) : d.games.map((g) => String(g.event_id));
      (openParam === "all" ? ids : openParam.split(",")).forEach((i) => openGames.add(i));
      if (openParam !== "all" && !openParam.includes(",") && qs.get("scroll") !== "0") scrollTo = openParam; openParam = null; }
    document.body.dataset.sport = want; document.body.dataset.loaded = "1";
    if (want === "nfl") renderNFL(d); else renderNBA(d);
    if (scrollTo) { const el = document.querySelector(`.game[data-game="${CSS.escape(scrollTo)}"]`); scrollTo = null; if (el) requestAnimationFrame(() => el.scrollIntoView({ block: "start" })); }
    countUp(document.body);
    window.dispatchEvent(new CustomEvent("odin:data", { detail: { sport: want, data: d } }));
  } catch (err) {
    $("#bets").innerHTML = `<div class="err"><b>Can't read the ${want.toUpperCase()} engine right now.</b><br>${esc(err.message)}<br>Nothing is shown rather than showing old or made-up numbers. Retrying in a minute.</div>`;
    $("#slate").innerHTML = ""; $("#leans").innerHTML = ""; setPulse(false, `${want.toUpperCase()} engine unreachable`);
  }
  timer = setTimeout(() => load(false), POLL_MS);
}
fetch("/logos/manifest.json", { cache: "no-cache" }).then((r) => r.ok ? r.json() : null).then((m) => { if (m) logos = m; })
  .catch(() => {}).finally(() => { paintToggle(); load(true); });
})();
