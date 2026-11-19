"use strict";
/* Parlay slip + betting calculator. Every number is either an engine figure or OdinMath applied to one. */
(() => {
const M = window.OdinMath, U = window.ODIN;
const { esc, am, pct, spct, sline, money, pt, teamLogo, bookChip } = U;
const $ = (s, r = document) => r.querySelector(s);
const LS_SLIP = "odinSlip.v1", LS_BANK = "odinBankroll.v1", LS_STAKE = "odinParlayStake.v1";
const data = { nfl: null, nba: null };
let slip = (() => { try { return JSON.parse(localStorage.getItem(LS_SLIP) || "[]"); } catch { return []; } })();
let joint = {}, jointState = { key: "", status: "idle", error: null, data: null };
let calc = null;           // calculator state
const FAM = { h2h: "ml", moneyline: "ml", spreads: "spread", spread: "spread", totals: "total", total: "total" };
const MKN = { ml: "Moneyline", spread: "Spread", total: "Total" };

/* ---------- engine config (stake math uses the engine's own Kelly settings) ---------- */
function cfg() {
  const c = data.nfl && data.nfl.bankroll && data.nfl.bankroll.config;
  if (c && c.kelly_fraction != null) return { kelly_fraction: c.kelly_fraction, max_bet_percent: c.max_bet_percent, unit: c.unit_size, src: "NFL engine bankroll_config" };
  const b = data.nba && data.nba.bankroll;
  if (b && b.kelly_fraction != null) return { kelly_fraction: b.kelly_fraction, max_bet_percent: b.max_bankroll_pct, unit: null, src: "NBA engine" };
  return null;
}
function engineBankroll() { return (data.nfl && data.nfl.bankroll && data.nfl.bankroll.current) ?? (data.nba && data.nba.bankroll && data.nba.bankroll.bankroll) ?? null; }
function bankroll() { const v = parseFloat(localStorage.getItem(LS_BANK)); return isFinite(v) && v > 0 ? v : engineBankroll(); }

/* ---------- leg index ---------- */
function index() {
  const m = new Map();
  for (const sp of ["nfl", "nba"]) {
    const d = data[sp]; if (!d) continue;
    const bets = new Set((d.bets || []).map((b) => b.leg_key));
    const leans = new Set((d.leans || []).map((b) => b.leg_key));
    for (const g of d.games || []) for (const l of g.legs || []) m.set(l.key, { ...l, isBet: bets.has(l.key), isLean: leans.has(l.key) });
  }
  return m;
}
let IDX = new Map();
const fam = (l) => FAM[l.market];
const gameKey = (l) => `${l.sport}|${l.game_id}`;
function legLabel(l) {
  const f = fam(l);
  if (f === "ml") return `${l.selection} ML`;
  if (f === "spread") return `${l.selection} ${sline(l.line)}`;
  return `${l.selection} ${l.line}`;
}
const gameLabel = (l) => `${l.away} @ ${l.home}`;
const legLogo = (l, cls) => fam(l) === "total" ? `<span class="duo">${teamLogo(l.sport, l.away, cls)}${teamLogo(l.sport, l.home, cls)}</span>` : teamLogo(l.sport, l.selection, cls);
function legTag(l) {
  if (l.isBet) return '<span class="ltag bet">ODIN BET</span>';
  if (l.sport === "nfl") return `<span class="ltag ${l.tier === "ACTIONABLE" ? "act" : ""}">${esc(l.tier)}</span>${l.calibrated ? "" : '<span class="ltag unc">uncalibrated</span>'}`;
  return `<span class="ltag unc">NBA gate closed</span>`;
}
function why(l) {
  if (l.started) return "game has started";
  if (l.stale) return "odds are stale — refresh pending";
  return "";
}

/* ---------- slip state ---------- */
function save() { localStorage.setItem(LS_SLIP, JSON.stringify(slip.map((s) => ({ key: s.key, sport: s.sport, snap: s.snap })))); }
function toast(msg, kind = "") {
  if (kind === "bad") $("#toasts").dataset.lastBlock = msg.replace(/<[^>]+>/g, "");
  const t = document.createElement("div"); t.className = `toast ${kind}`; t.innerHTML = msg; $("#toasts").appendChild(t);
  requestAnimationFrame(() => t.classList.add("in"));
  setTimeout(() => { t.classList.remove("in"); setTimeout(() => t.remove(), 400); }, 4200);
}
function conflict(l) {
  for (const s of slip) {
    const o = IDX.get(s.key) || s.snap;
    if (s.key === l.key) return "already on the slip";
    if (gameKey(o) === gameKey(l) && fam(o) === fam(l)) {
      const opposite = fam(l) === "total" ? o.selection !== l.selection : o.selection !== l.selection;
      return opposite ? `<b>Blocked:</b> ${esc(legLabel(o))} and ${esc(legLabel(l))} are opposite sides of the same market — they can't both win.`
                      : `<b>Blocked:</b> ${esc(legLabel(o))} and ${esc(legLabel(l))} are two lines of the same market in one game. Keep one.`;
    }
  }
  return null;
}
function addLeg(key) {
  const l = IDX.get(key); if (!l) return toast("That price is no longer in the engine's current cycle.", "bad");
  if (l.started) return toast(`<b>${esc(legLabel(l))}</b>: the game has started, so the pregame price is gone.`, "bad");
  const c = conflict(l); if (c) return toast(c, "bad");
  if (slip.length >= 10) return toast("Slip is full (10 legs).", "bad");
  const same = slip.some((s) => gameKey(IDX.get(s.key) || s.snap) === gameKey(l));
  slip.push({ key, sport: l.sport, snap: l }); save();
  if (same) toast(`<b>Correlated:</b> ${esc(legLabel(l))} is in the same game as another leg. Independence math doesn't apply; ODIN ${l.sport === "nfl" ? "prices these together from its own simulation" : "has no joint model for NBA, so no combined probability"}.`, "warn");
  openSlip(true); renderSlip(key);
}
function removeLeg(key) { slip = slip.filter((s) => s.key !== key); save(); renderSlip(); }

/* ---------- engine joint for same-game NFL legs (and an all-simulation cross-reference) ---------- */
function refreshJoint() {
  const nfl = slip.map((s) => IDX.get(s.key)).filter((l) => l && l.sport === "nfl" && !l.started);
  const ids = nfl.map((l) => l.decision_id).sort();
  const k = ids.join(",");
  if (!ids.length) { jointState = { key: "", status: "idle" }; joint = {}; return; }
  if (k === jointState.key && jointState.status !== "error") return;
  jointState = { key: k, status: "loading" }; joint = {};
  fetch(`/api/nfl/parlay?ids=${encodeURIComponent(k)}`, { cache: "no-store" }).then((r) => r.json()).then((d) => {
    if (jointState.key !== k) return;
    if (!d.ok) { jointState = { key: k, status: "error", error: d.error }; renderSlip(); return; }
    joint = {};
    for (const [gid, g] of Object.entries(d.games || {})) if (g.ok && g.legs.length > 1) joint[`nfl|${gid}`] = { win: g.joint_probability, push: g.push_probability, fair: g.fair_american };
    jointState = { key: k, status: "ok", data: d }; renderSlip();
  }).catch((e) => { if (jointState.key === k) { jointState = { key: k, status: "error", error: String(e) }; renderSlip(); } });
}

/* ---------- slip render ---------- */
function stakeVal() { const v = parseFloat(localStorage.getItem(LS_STAKE)); return isFinite(v) && v > 0 ? v : 10; }
function singleBooks(legs) {
  if (!legs.length || legs.some((l) => l.sport !== "nfl")) return null;
  const bi = (data.nfl && data.nfl.book_index) || {};
  const maps = legs.map((l) => new Map(l.books.map((b) => [b[0], b[1]])));
  const keys = [...maps[0].keys()].filter((k) => maps.every((m) => m.has(k)));
  return keys.map((k) => ({ book: bi[k] || { key: k, name: k }, dec: maps.reduce((a, m) => a * M.americanToDecimal(m.get(k)), 1) }))
    .sort((a, b) => b.dec - a.dec);
}
function renderSlip(flashKey) {
  const el = $("#slipBody"); if (!el) return;
  const live = slip.map((s) => ({ s, l: IDX.get(s.key) }));
  const gone = live.filter((x) => !x.l || x.l.started);
  const legs = live.filter((x) => x.l && !x.l.started).map((x) => x.l);
  const n = legs.length;
  $("#slipFab").classList.toggle("has", slip.length > 0);
  refreshJoint();
  const byGame = {}; legs.forEach((l) => { (byGame[gameKey(l)] = byGame[gameKey(l)] || []).push(l); });
  const sgGames = Object.entries(byGame).filter(([, v]) => v.length > 1);
  const stake = stakeVal(), br = bankroll(), c = cfg();
  const mlegs = legs.map((l) => ({ gameKey: gameKey(l), dec: M.americanToDecimal(l.price), p: l.odin_p, push: l.push || 0, market_p: l.market_p }));
  const r = n ? M.slipMath(mlegs, joint, stake, br, c) : null;
  const fabTxt = n >= 2 ? `${n} legs · ${am(r.american)}` : n === 1 ? "1 leg" : (slip.length ? `${slip.length} gone` : "Parlay");
  $("#slipFabTxt").textContent = fabTxt; $("#slipCount").textContent = n;
  const sb = n >= 2 && !sgGames.length ? singleBooks(legs) : null;
  const pending = sgGames.some(([k]) => k.startsWith("nfl|")) && jointState.status === "loading";
  const legsHtml = live.map(({ s, l }) => {
    const x = l || s.snap; const dead = !l || l.started;
    const moved = l && s.snap && s.snap.price !== l.price;
    const corr = l && byGame[gameKey(l)] && byGame[gameKey(l)].length > 1;
    return `<li class="leg ${dead ? "dead" : ""} ${corr ? "corr" : ""} ${flashKey === s.key ? "new" : ""}" data-key="${esc(s.key)}">
      ${legLogo(x, "logo-leg")}
      <div class="lg-main"><div class="lg-pick">${esc(legLabel(x))} <span class="lg-px">${am(x.price)}</span>${moved ? `<span class="moved">was ${am(s.snap.price)}</span>` : ""}</div>
        <div class="lg-sub">${esc(x.sport.toUpperCase())} · ${esc(gameLabel(x))} · ${pt(x.kickoff_at_utc)}</div>
        <div class="lg-sub">${bookChip(x.book)} ${legTag(x)}</div>
        ${dead ? `<div class="lg-dead">${!l ? "No longer in the engine's current cycle — excluded" : "Game started — excluded"}</div>` :
          `<div class="lg-p"><span>ODIN <b>${pct(x.odin_p)}</b></span><span>Market <b>${pct(x.market_p)}</b></span><span>EV <b class="${x.ev >= 0 ? "g" : "r"}">${spct(x.ev)}</b></span></div>`}
      </div>
      <div class="lg-act"><button class="ic" data-calc="${esc(s.key)}" title="Open in calculator">=</button><button class="ic x" data-rm="${esc(s.key)}" title="Remove">×</button></div></li>`;
  }).join("");
  let summary = "";
  if (n === 1) summary = `<div class="slip-one">One leg is a straight bet. Add another leg for a parlay, or open it in the calculator.</div>`;
  if (n >= 2) {
    const corrBanner = sgGames.length ? `<div class="corr-banner"><b>⚠ CORRELATED LEGS</b> ${sgGames.map(([k, v]) => `${esc(gameLabel(v[0]))}: ${v.map((l) => esc(legLabel(l))).join(" + ")}`).join(" · ")}<br>
      Same-game legs move together, so multiplying their prices or probabilities is wrong. Books price these as same-game parlays with their own adjustment, so the product price below is <b>not offered</b> and no EV or payout is computed from it.
      ${sgGames.some(([k]) => k.startsWith("nba|")) ? "<br><b>NBA:</b> the NBA engine has no joint model, so ODIN's combined probability is not available." : ""}
      ${sgGames.some(([k]) => k.startsWith("nfl|")) ? `<br><b>NFL:</b> ODIN prices same-game legs jointly from its ${Number((data.nfl.report || {}).simulations_per_game || 0).toLocaleString()} stored simulations (engine custom_parlay; uncalibrated).` : ""}</div>` : "";
    const sim = jointState.status === "ok" && jointState.data && jointState.data.overall && jointState.data.overall.joint_probability != null ? jointState.data.overall : null;
    const nflOnly = legs.every((l) => l.sport === "nfl");
    summary = `${corrBanner}
      <div class="sum">
        <div class="sum-hero"><div><div class="k">${sgGames.length ? "Product of leg prices (not offered)" : "Parlay price · best book per leg"}</div>
          <div class="big ${sgGames.length ? "strike" : ""}" data-count-am="${r.american}">${am(r.american)}</div><div class="sm">decimal ${r.decimal.toFixed(3)}</div></div>
          <div class="ring" style="--p:${r.odin ? Math.min(100, r.odin.win * 100).toFixed(2) : 0}"><div><b>${r.odin ? pct(r.odin.win, r.odin.win < 0.1 ? 2 : 1) : pending ? "…" : "—"}</b><span>ODIN hits</span></div></div></div>
        <div class="rows">
          <div class="row"><span>ODIN combined probability</span><b>${r.odin ? pct(r.odin.win, 2) : pending ? "computing…" : "not available"}</b></div>
          ${r.odin && r.odin.push > 1e-6 ? `<div class="row sub"><span>…a leg pushes, none lose</span><b>${pct(r.odin.push, 2)}</b></div>` : ""}
          <div class="row"><span>Market no-vig combined</span><b>${r.market != null ? pct(r.market, 2) : sgGames.length ? "n/a (correlated)" : "—"}</b></div>
          <div class="row"><span>ODIN fair price${sgGames.length ? " (what a same-game price must beat)" : ""}</span><b>${r.odin ? am(r.odin.fairAmerican) : "—"}</b></div>
          ${!sgGames.length ? `<div class="row ev"><span>Expected value</span><b class="${r.ev >= 0 ? "g" : "r"}">${r.ev != null ? `${spct(r.ev)} · ${r.evStake >= 0 ? "+" : "−"}${money(Math.abs(r.evStake))}` : "—"}</b></div>` : ""}
          ${sim && nflOnly ? `<div class="row sub"><span>Engine simulation joint (raw, uncalibrated)</span><b>${pct(sim.joint_probability, 2)} · fair ${am(sim.fair_american)}</b></div>` : ""}
        </div>
        <label class="stake">Stake <span>$</span><input id="slipStake" inputmode="decimal" value="${stake}"></label>
        ${!sgGames.length ? `<div class="pay"><div><span>Payout</span><b>${money(r.payout)}</b></div><div><span>Profit</span><b>${money(r.profit)}</b></div></div>` : ""}
        ${sb ? `<div class="sbooks"><div class="k">One book, every leg${sb.length ? "" : ": none quotes all of these legs"}</div>${sb.slice(0, 4).map((b) => `<div class="sbk">${bookChip(b.book)}<b>${am(M.decimalToAmerican(b.dec))}</b><span>${money(stake * b.dec)}</span></div>`).join("")}</div>` :
          (n >= 2 && legs.some((l) => l.sport === "nba") && !sgGames.length ? `<div class="sbooks"><div class="k">NBA legs carry the engine's best price; per-book NBA prices aren't stored, so a single-book price isn't shown.</div></div>` : "")}
        <div class="kelly-ref"><span class="unv">UNVALIDATED</span> Kelly reference: ${r.kelly ? `full ${spct(r.kelly.full, 2)} · quarter → ${money(r.kelly.stake)} on ${money(br)}${r.kelly.capped ? " (5% cap)" : ""}` : "n/a"}. <b>Not a suggested stake</b> — parlay probabilities have never been calibrated by the engine.</div>
      </div>`;
  }
  el.innerHTML = `<div class="unval-badge"><span>PARLAY · UNVALIDATED</span><small>Not an ODIN bet. The engine marks parlay probabilities <b>${esc(((data.nfl || {}).parlay_policy || {}).calibration_status ? data.nfl.parlay_policy.calibration_status.join(", ") : "UNVALIDATED")}</b>: never calibrated against results.</small></div>
    ${slip.length ? `<ul class="legs">${legsHtml}</ul>` : `<div class="slip-empty"><b>Tap + on any price</b> to build a slip. Bets, leans, and every line ODIN priced are available, each at its best real book price.</div>`}
    ${summary}
    ${gone.length ? `<div class="slip-gone">${gone.length} leg${gone.length > 1 ? "s" : ""} excluded (started or no longer priced). <button class="lnk" data-prune>Remove</button></div>` : ""}
    ${slip.length ? `<div class="slip-foot"><button class="btn ghost" data-clear>Clear slip</button><button class="btn ghost" data-share>Share</button>${n >= 2 && !sgGames.length ? `<button class="btn" data-hedge-slip>Hedge this slip</button>` : ""}</div>` : ""}`;
  if (flashKey) requestAnimationFrame(() => { const b = $("#slipBody .big"); if (b) { b.classList.remove("pop"); void b.offsetWidth; b.classList.add("pop"); } });
}
function openSlip(v) { document.body.classList.toggle("slip-open", v ?? !document.body.classList.contains("slip-open")); }

/* ---------- calculator ---------- */
function openCalc(prefill, tab = "single") {
  const l = prefill && IDX.get(prefill);
  const c = cfg();
  calc = {
    tab, key: l ? l.key : null, leg: l || null, mode: "american",
    odds: l ? am(l.price) : "", opp: l && l.opp && l.opp.price != null ? am(l.opp.price) : "",
    p: l ? +(l.odin_p * 100).toFixed(2) : "", push: l ? +((l.push || 0) * 100).toFixed(2) : 0,
    stake: l && l.isBet ? (betStake(l) ?? c?.unit ?? 100) : (c && c.unit) || 100,
    // the inputs show 2 dp; until edited, the math uses the engine's exact values
    exact: l ? { p: String(+(l.odin_p * 100).toFixed(2)), pv: l.odin_p, push: String(+((l.push || 0) * 100).toFixed(2)), qv: l.push || 0 } : null,
    h: l ? { s: (c && c.unit) || "", o1: am(l.price), o2: l.opp && l.opp.price != null ? am(l.opp.price) : "", cur: "", custom: "", leg: l }
         : { s: "", o1: "", o2: "", cur: "", custom: "" },
  };
  document.body.classList.add("calc-open"); renderCalc();
}
function betStake(l) { const d = data[l.sport]; const b = d && (d.bets || []).find((x) => x.leg_key === l.key); return b ? b.stake : null; }
function closeCalc() { document.body.classList.remove("calc-open"); }
function decOf(text, mode) { try { return M.parseOdds(text, mode); } catch { return null; } }
function row(k, v, cls = "") { return `<div class="crow ${cls}"><span>${k}</span><b>${v}</b></div>`; }
function renderCalc(focusId) {
  if (!calc) return;
  const c = cfg(), br = bankroll(), l = calc.leg;
  const tabs = `<div class="ctabs"><button data-ctab="single" class="${calc.tab === "single" ? "on" : ""}">Single bet</button><button data-ctab="hedge" class="${calc.tab === "hedge" ? "on" : ""}">Hedge · cash-out</button></div>`;
  let body = "";
  if (calc.tab === "single") {
    const dec = decOf(calc.odds, calc.mode), od = calc.opp ? decOf(calc.opp, calc.mode) : null;
    const ex = calc.exact;
    const p = calc.p === "" ? null : (ex && String(calc.p) === ex.p ? ex.pv : Number(calc.p) / 100);
    const q = ex && String(calc.push) === ex.push ? ex.qv : Number(calc.push || 0) / 100;
    const edited = l && (p == null || Math.abs(p - l.odin_p) > 1e-12 || Math.abs(q - (l.push || 0)) > 1e-12);
    let r = null, err = null;
    if (!calc.odds) err = "Enter a price to start. Tap = on any line in a game to prefill it from the engine.";
    else if (!dec) err = "Enter valid odds (American like -110 or +150, decimal like 1.91, or fractional like 10/11).";
    else if (p != null && !(p > 0 && p < 1 && q >= 0 && p + q <= 1)) err = "Probabilities must be between 0 and 100%, win + push ≤ 100%.";
    else r = M.singleBet({ dec, oppDec: od, p, push: q, stake: Number(calc.stake) || 0, bankroll: br, cfg: c });
    const head = l ? `<div class="cleg">${legLogo(l, "logo-leg")}<div><b>${esc(legLabel(l))}</b> <span>${am(l.price)}</span><div class="lg-sub">${esc(l.sport.toUpperCase())} · ${esc(gameLabel(l))} · ${bookChip(l.book)} ${legTag(l)}</div></div>
      <button class="btn sm" data-add="${esc(l.key)}">+ Slip</button></div>` : `<div class="cleg manual"><b>Manual entry</b><span>Type any price. Add the other side's price for a no-vig fair line.</span></div>`;
    const inputs = `<div class="cin">
      <div class="seg" role="group">${["american", "decimal", "fractional"].map((m) => `<button data-mode="${m}" class="${calc.mode === m ? "on" : ""}">${m[0].toUpperCase() + m.slice(1)}</button>`).join("")}</div>
      <label>Your price<input id="cOdds" value="${esc(calc.odds)}" placeholder="e.g. -110, 1.91, 10/11" inputmode="text" autocomplete="off"></label>
      <label>Other side's price <small>${l && l.opp ? (l.sport === "nfl" ? `${esc(l.opp.selection)}${l.opp.line != null ? " " + esc(sline(l.opp.line)) : ""} · same book` : `${esc(l.opp.selection)} · best price`) : "for no-vig"}</small><input id="cOpp" value="${esc(calc.opp)}" placeholder="optional" inputmode="text" autocomplete="off"></label>
      <label>ODIN win % <small>${l ? (edited ? '<span class="edited">edited</span>' : "engine") : "optional"}</small><input id="cP" value="${esc(calc.p)}" placeholder="your estimate" inputmode="decimal"></label>
      <label>Push % <small>${l ? "engine" : ""}</small><input id="cPush" value="${esc(calc.push)}" inputmode="decimal"></label>
      <label>Stake $<input id="cStake" value="${esc(calc.stake)}" inputmode="decimal"></label>
      <label>Bankroll $ <small>saved on this device</small><input id="cBank" value="${esc(br ?? "")}" inputmode="decimal"></label>
      <div class="cfg">Quarter-Kelly math uses the engine's settings: ${c ? `${c.kelly_fraction} Kelly, cap ${(c.max_bet_percent * 100).toFixed(0)}% (${esc(c.src)})` : "unavailable"}.</div></div>`;
    let outs = `<div class="cerr">${esc(err || "")}</div>`, hero = "";
    if (r) {
      const evCls = r.evPerDollar == null ? "" : r.evPerDollar >= 0 ? "g" : "r";
      const kellyNote = !r.kelly ? "" : l && l.isBet ? (Math.abs((betStake(l) ?? -1) - r.kelly.stake) < 0.005 && !edited && Math.abs(br - engineBankroll()) < 0.005 ? "matches the engine's stake" : "engine's stake is for the engine bankroll and probability") : "math only · not an ODIN bet";
      hero = `<div class="chero">
          <div><span>EV on ${money(Number(calc.stake) || 0)}</span><b class="${evCls}">${r.evStake != null ? `${r.evStake >= 0 ? "+" : "−"}${money(Math.abs(r.evStake))}` : "—"}</b><small>${r.evPerDollar != null ? `${spct(r.evPerDollar, 2)} per $1` : "add ODIN %"}</small></div>
          <div><span>Quarter Kelly</span><b class="s">${r.kelly ? money(r.kelly.stake) : "—"}</b><small>${r.kelly ? `${r.kelly.capped ? "capped · " : ""}${esc(kellyNote)}` : ""}</small></div>
          <div><span>Payout</span><b>${money(r.payout)}</b><small>profit ${money(r.profit)}</small></div></div>`;
      outs = `<div class="cgrid">
          <div class="cgroup"><h5>Price</h5>${row("American", am(r.american) + (Math.abs(r.americanExact - r.american) > 0.004 ? ` <small>(${r.americanExact > 0 ? "+" : ""}${r.americanExact.toFixed(2)})</small>` : ""))}${row("Decimal", r.decimal.toFixed(4))}${row("Fractional", esc(r.fraction.text))}${row("Implied probability", pct(r.implied, 2))}${row(q > 0 ? "Break-even win % <small>(push refunds)</small>" : "Break-even win %", pct(r.breakEven, 2))}</div>
          <div class="cgroup"><h5>Market</h5>${r.noVig ? row("No-vig fair probability", pct(r.noVig.p, 2)) + row("No-vig fair price", am(r.noVig.fairAmerican)) + row("Other side, no-vig", pct(r.noVig.other, 2)) + row("Book hold", pct(r.noVig.hold, 2)) : row("No-vig", "add the other side's price")}
            ${l && l.market_p != null ? row(l.sport === "nfl" ? "Engine market probability" : "Engine market (consensus)", pct(l.market_p, 2), "eng") : ""}</div>
          <div class="cgroup"><h5>ODIN</h5>${r.odin ? row("ODIN probability", pct(r.odin.p, 2)) + row("ODIN fair price", am(r.odin.fairAmerican)) + row("Edge vs no-vig", r.edge != null ? spct(r.edge, 2) : "—") + row("EV per $1", spct(r.evPerDollar, 2)) + row("Full Kelly", r.kelly ? spct(r.kelly.full, 2) : "—")
            + (l && l.ev != null && !edited ? row("Engine EV (same price)", spct(l.ev, 2), "eng") : "") : row("ODIN probability", "—")}</div>
        </div>`;
    }
    body = head + hero + `<div class="cwrap">${inputs}<div class="cout">${outs}</div></div>`;
  } else {
    const h = calc.h, S = Number(h.s), D1 = decOf(h.o1, calc.mode), D2 = decOf(h.o2, calc.mode), DC = h.cur ? decOf(h.cur, calc.mode) : null;
    let out = "", hhero = "";
    if (!(S > 0) || !D1 || !D2) out = `<div class="cerr">${h.slip ? "Your parlay's stake and price are filled in. Enter the price you can get on the other side of the last open leg to see the hedge." : "Enter the open bet's stake and price, and the price you can get on the other side now."}</div>`;
    else {
      const r = M.hedge(S, D1, D2);
      const pOrig = DC ? M.noVig(DC, D2).a : null;
      const cust = h.custom !== "" && Number(h.custom) >= 0 ? r.custom(Number(h.custom)) : null;
      hhero = `<div class="chero">
        <div><span>Lock in</span><b class="${r.equal.net >= 0 ? "g" : "r"}">${r.equal.net >= 0 ? "+" : "−"}${money(Math.abs(r.equal.net))}</b><small>hedge ${money(r.equal.stake)} at ${am(M.decimalToAmerican(D2))}</small></div>
        <div><span>Free-roll</span><b>${money(r.breakEven.stake)}</b><small>if open bet wins: +${money(r.breakEven.netIfOriginalWins)} · else $0</small></div>
        <div><span>Fair cash-out</span><b>${pOrig != null ? money(M.cashOutFair(S * D1, pOrig)) : "—"}</b><small>${pOrig != null ? `${pct(pOrig, 1)} no-vig to win now` : "add the open side's current price"}</small></div></div>`;
      out = `<div class="cgrid"><div class="cgroup"><h5>Equal result either way</h5>${row("Hedge stake", money(r.equal.stake))}${row("Net if open bet wins", money(S * (D1 - 1) - r.equal.stake))}${row("Net if hedge wins", money(r.equal.stake * (D2 - 1) - S))}</div>
          <div class="cgroup"><h5>Your hedge amount</h5><label class="inl">Hedge $<input id="hCustom" value="${esc(h.custom)}" inputmode="decimal"></label>${cust ? row("Net if open bet wins", `${cust.netIfOriginalWins >= 0 ? "+" : "−"}${money(Math.abs(cust.netIfOriginalWins))}`) + row("Net if hedge wins", `${cust.netIfHedgeWins >= 0 ? "+" : "−"}${money(Math.abs(cust.netIfHedgeWins))}`) : ""}</div>
          <div class="cgroup"><h5>Ticket</h5>${row("Potential payout", money(S * D1))}${row("Open-bet price", am(M.decimalToAmerican(D1)))}${pOrig != null ? row("Fair cash-out", money(M.cashOutFair(S * D1, pOrig))) + row("A book offer below fair costs you", "the difference") : ""}</div></div>`;
    }
    body = `<div class="cleg manual"><b>Hedge or cash out an open bet</b><span>Uses the same odds parser. A cash-out offer below the fair value is the book keeping the difference.</span></div>${hhero}
      <div class="cwrap"><div class="cin">
        <div class="seg" role="group">${["american", "decimal", "fractional"].map((m) => `<button data-mode="${m}" class="${calc.mode === m ? "on" : ""}">${m[0].toUpperCase() + m.slice(1)}</button>`).join("")}</div>
        <label>Open bet stake $<input id="hS" value="${esc(h.s)}" placeholder="amount you bet" inputmode="decimal"></label>
        <label>Open bet price${h.leg ? ` <small>${esc(legLabel(h.leg))}</small>` : h.slip ? " <small>your parlay</small>" : ""}<input id="hO1" value="${esc(h.o1)}" placeholder="price you got"></label>
        <label>Other side's price now${h.leg && h.leg.opp ? ` <small>${esc(h.leg.opp.selection)} · ${h.leg.sport === "nfl" ? "same book" : "best price"}</small>` : ""}<input id="hO2" value="${esc(h.o2)}" placeholder="price on the other side"></label>
        <label>Open side's price now <small>optional, for fair cash-out</small><input id="hCur" value="${esc(h.cur)}"></label></div>
      <div class="cout">${out}</div></div>`;
  }
  $("#calcBody").innerHTML = tabs + body;
  markAdded();
  if (focusId) { const f = document.getElementById(focusId); if (f) { f.focus(); const v = f.value; f.setSelectionRange && f.type !== "number" && f.setSelectionRange(v.length, v.length); } }
}
const CALC_FIELDS = { cOdds: "odds", cOpp: "opp", cP: "p", cPush: "push", cStake: "stake" };
document.addEventListener("input", (e) => {
  const id = e.target.id;
  if (!calc && id !== "slipStake") return;
  if (CALC_FIELDS[id]) { calc[CALC_FIELDS[id]] = e.target.value; renderCalc(id); }
  else if (id === "cBank") { const v = parseFloat(e.target.value); if (v > 0) localStorage.setItem(LS_BANK, String(v)); else localStorage.removeItem(LS_BANK); renderCalc(id); renderSlip(); }
  else if (id === "hS" || id === "hO1" || id === "hO2" || id === "hCur" || id === "hCustom") { calc.h[{ hS: "s", hO1: "o1", hO2: "o2", hCur: "cur", hCustom: "custom" }[id]] = e.target.value; renderCalc(id); }
  else if (id === "slipStake") { const v = parseFloat(e.target.value); if (v > 0) localStorage.setItem(LS_STAKE, String(v)); renderSlip(); const f = $("#slipStake"); f.focus(); f.setSelectionRange(f.value.length, f.value.length); }
});
function convert(text, from, to) {
  const d = decOf(text, from); if (!d) return text;
  return to === "american" ? am(M.decimalToAmerican(d)) : to === "decimal" ? d.toFixed(3).replace(/0+$/, "").replace(/\.$/, ".0") : M.decimalToFraction(d).text;
}
document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-add],[data-calc],[data-rm],[data-clear],[data-share],[data-prune],[data-mode],[data-ctab],[data-hedge-slip],#slipFab,#slipClose,#calcClose,#calcFab,#calc");
  if (!t) return;
  if (t.id === "calc") { if (e.target === t) closeCalc(); return; }
  e.stopPropagation();
  if (t.dataset.add) return addLeg(t.dataset.add);
  if (t.dataset.calc !== undefined && t.dataset.calc !== "") return openCalc(t.dataset.calc);
  if (t.dataset.rm) return removeLeg(t.dataset.rm);
  if (t.dataset.clear !== undefined) { slip = []; save(); return renderSlip(); }
  if (t.dataset.share !== undefined) return shareLink();
  if (t.dataset.prune !== undefined) { slip = slip.filter((s) => { const l = IDX.get(s.key); return l && !l.started; }); save(); return renderSlip(); }
  if (t.dataset.mode) {
    const from = calc.mode, to = t.dataset.mode; if (from === to) return;
    if (calc.tab === "single") { calc.odds = convert(calc.odds, from, to); if (calc.opp) calc.opp = convert(calc.opp, from, to); }
    else { for (const k of ["o1", "o2", "cur"]) if (calc.h[k]) calc.h[k] = convert(calc.h[k], from, to); }
    calc.mode = to; return renderCalc();
  }
  if (t.dataset.ctab) { calc.tab = t.dataset.ctab; return renderCalc(); }
  if (t.dataset.hedgeSlip !== undefined) {
    const legs = slip.map((s) => IDX.get(s.key)).filter((l) => l && !l.started);
    const dec = legs.reduce((a, l) => a * M.americanToDecimal(l.price), 1);
    openCalc(null, "hedge"); calc.h.s = stakeVal(); calc.h.slip = true; calc.h.o1 = am(M.decimalToAmerican(dec)); return renderCalc();
  }
  if (t.id === "slipFab") return openSlip();
  if (t.id === "slipClose") return openSlip(false);
  if (t.id === "calcClose") return closeCalc();
  if (t.id === "calcFab") return openCalc(null);
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { if (document.body.classList.contains("calc-open")) closeCalc(); else openSlip(false); } });

/* ---------- wiring ---------- */
async function ensure(sp) {
  if (data[sp]) return;
  try { const r = await fetch(`/api/${sp}`, { cache: "no-store" }); const d = await r.json(); if (d.ok) data[sp] = d; } catch { /* slip shows the leg as gone */ }
}
const QS = new URLSearchParams(location.search);
let urlState = { slip: QS.get("slip"), calc: QS.get("calc"), stake: QS.get("stake"), hedge: QS.get("hedge") };
function shareLink() {
  const u = new URL(location.href); u.search = ""; u.searchParams.set("slip", slip.map((s) => s.key).join(","));
  const link = u.toString();
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(link).then(() => toast("Slip link copied. Prices re-check against the engine when it's opened."));
  else toast(`Slip link (prices re-check when opened):<br><input class="sharein" value="${esc(link)}" onclick="this.select()" readonly>`);
}
window.addEventListener("odin:data", async (e) => {
  data[e.detail.sport] = e.detail.data;
  if (urlState.slip) {  // shared slip link: ?slip=<leg key>,<leg key>
    const keys = urlState.slip.split(",").filter(Boolean); urlState.slip = null; slip = [];
    for (const k of keys) { const sp = k.split("|")[0]; if (sp !== e.detail.sport) { data[sp] = null; await ensure(sp); } }
    IDX = index(); if (urlState.stake && +urlState.stake > 0) localStorage.setItem(LS_STAKE, String(+urlState.stake));
    keys.forEach(addLeg);
  }
  const need = new Set(slip.map((s) => s.sport)); need.delete(e.detail.sport);
  for (const sp of need) { data[sp] = null; await ensure(sp); }
  IDX = index(); markAdded(); renderSlip(); if (calc && calc.key) { const l = IDX.get(calc.key); if (l) calc.leg = l; renderCalc(); }
  if (urlState.calc) { const k = urlState.calc; urlState.calc = null; openCalc(k === "manual" ? null : k); }
  if (urlState.hedge) { const hv = urlState.hedge; urlState.hedge = null;
    if (IDX.has(hv)) openCalc(hv, "hedge");
    else { const legs = slip.map((s) => IDX.get(s.key)).filter((l) => l && !l.started);
      openCalc(null, "hedge"); if (legs.length > 1) { calc.h.s = stakeVal(); calc.h.slip = true; calc.h.o1 = am(M.decimalToAmerican(legs.reduce((a, l) => a * M.americanToDecimal(l.price), 1))); renderCalc(); } } }
});
function markAdded() { const on = new Set(slip.map((s) => s.key)); document.querySelectorAll("[data-add]").forEach((b) => b.classList.toggle("on", on.has(b.dataset.add))); }
new MutationObserver(markAdded).observe(document.getElementById("main"), { childList: true, subtree: true });
const _render = renderSlip; renderSlip = (k) => { _render(k); markAdded(); }; // eslint-disable-line no-func-assign
window.ODINBET = { addLeg, openCalc, openSlip, state: () => ({ slip, joint, jointState, calc }), index: () => IDX };
})();
