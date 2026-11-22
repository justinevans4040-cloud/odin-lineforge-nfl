/* ODIN betting math. Pure functions, no DOM. Mirrors the engine's formulas
   (odin_nfl.domain / custom_parlay / bet_ledger.kelly_stake) so the UI and engine agree. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.OdinMath = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  const isNum = (x) => typeof x === "number" && Number.isFinite(x);

  function americanToDecimal(a) {
    a = Number(a);
    if (!isNum(a) || Math.abs(a) < 100) throw new Error("American odds must be <= -100 or >= +100");
    return a > 0 ? 1 + a / 100 : 1 + 100 / -a;
  }
  // Exact (unrounded) American value; rounding is a display choice.
  function decimalToAmericanExact(d) {
    d = Number(d);
    if (!isNum(d) || d <= 1) throw new Error("decimal odds must be > 1");
    return d >= 2 ? (d - 1) * 100 : -100 / (d - 1);
  }
  function decimalToAmerican(d) { const a = Math.round(decimalToAmericanExact(d)); return a === -100 ? 100 : a; }
  function gcd(a, b) { a = Math.abs(a); b = Math.abs(b); while (b) { [a, b] = [b, a % b]; } return a || 1; }
  // Fractional odds = profit per unit staked, as a reduced fraction.
  function americanToFraction(a) {
    americanToDecimal(a); // validates
    a = Number(a);
    let n, d;
    if (Number.isInteger(a)) { if (a > 0) { n = a; d = 100; } else { n = 100; d = -a; } }
    else return decimalToFraction(americanToDecimal(a));
    const g = gcd(n, d);
    return { num: n / g, den: d / g, text: `${n / g}/${d / g}` };
  }
  // Best rational approximation of (decimal - 1) with denominator <= maxDen (continued fractions).
  function decimalToFraction(dec, maxDen = 1000) {
    const x = Number(dec) - 1;
    if (!isNum(x) || x <= 0) throw new Error("decimal odds must be > 1");
    let [h0, h1, k0, k1] = [0, 1, 1, 0], v = x;
    for (let i = 0; i < 64; i++) {
      const a = Math.floor(v);
      const h2 = a * h1 + h0, k2 = a * k1 + k0;
      if (k2 > maxDen) break;
      [h0, h1, k0, k1] = [h1, h2, k1, k2];
      if (Math.abs(v - a) < 1e-12) break;
      v = 1 / (v - a);
      if (Math.abs(h1 / k1 - x) < 1e-12) break;
    }
    const g = gcd(h1, k1);
    return { num: h1 / g, den: k1 / g, text: `${h1 / g}/${k1 / g}` };
  }
  function fractionToDecimal(num, den) {
    num = Number(num); den = Number(den);
    if (!isNum(num) || !isNum(den) || num <= 0 || den <= 0) throw new Error("fraction must be positive");
    return 1 + num / den;
  }
  // Parse "−110", "+150", "2.5", "3/2" into decimal odds.
  function parseOdds(text, mode) {
    const t = String(text).trim().replace(/\u2212/g, "-");
    if (mode === "fractional" || (!mode && /^\d+(\.\d+)?\s*\/\s*\d+(\.\d+)?$/.test(t))) {
      const [n, d] = t.split("/").map(Number); return fractionToDecimal(n, d);
    }
    if (mode === "decimal" || (!mode && /^\d+\.\d+$/.test(t) && Number(t) < 100)) {
      const d = Number(t); if (!isNum(d) || d <= 1) throw new Error("decimal odds must be > 1"); return d;
    }
    return americanToDecimal(Number(t));
  }
  const impliedProbability = (dec) => 1 / dec;          // also the break-even win rate (no pushes)
  // Break-even win probability when a push refunds the stake: p*dec + push - 1 = 0.
  const breakEven = (dec, push = 0) => (1 - push) / dec;
  // Two-way no-vig: normalise both implied probabilities to sum to 1.
  function noVig(decA, decB) {
    const ia = 1 / decA, ib = 1 / decB, s = ia + ib;
    return { a: ia / s, b: ib / s, overround: s - 1, hold: 1 - 1 / s };
  }
  // Engine fair price: decimal where EV = 0, pushes refunded. custom_parlay.fair_american.
  function fairDecimal(p, push = 0) {
    if (!(p > 0 && p < 1) || push < 0) throw new Error("invalid probability");
    const d = (1 - push) / p;
    if (d <= 1) throw new Error("invalid fair decimal");
    return d;
  }
  const fairAmerican = (p, push = 0) => decimalToAmerican(fairDecimal(p, push));
  // EV per $1 staked; win pays dec, push refunds, loss loses stake.
  const evPerDollar = (p, dec, push = 0) => p * (dec - 1) - (1 - p - push);
  const payout = (stake, dec) => stake * dec;
  const profit = (stake, dec) => stake * (dec - 1);
  // odin_nfl.bet_ledger.kelly_stake, line for line.
  function kelly(p, push, dec, bankroll, cfg) {
    const b = dec - 1;
    p = Math.max(0, Number(p));
    const q = Math.max(0, 1 - p - Math.max(0, Number(push || 0)));
    if (b <= 0) return { full: 0, fraction: 0, stake: 0, capped: false };
    const full = (b * p - q) / b;
    if (full <= 0) return { full, fraction: 0, stake: 0, capped: false };
    const raw = cfg.kelly_fraction * full;
    const fraction = Math.min(cfg.max_bet_percent, raw);
    return { full, fraction, stake: round2(Math.max(0, bankroll * fraction)), capped: raw > cfg.max_bet_percent };
  }
  // Python round(x, 2): rounds the exact binary value, exact ties to even. toFixed(60) prints the exact expansion.
  function round2(x) {
    if (!isNum(x)) return x;
    const neg = x < 0, t = Math.abs(x).toFixed(60), [ip, fp] = t.split(".");
    const cents = BigInt(ip + fp.slice(0, 2)), rest = fp.slice(2);
    let up;
    if (rest[0] > "5") up = true;
    else if (rest[0] < "5") up = false;
    else up = /[1-9]/.test(rest.slice(1)) ? true : cents % 2n === 1n;
    const v = Number(up ? cents + 1n : cents) / 100;
    return neg ? -v : v;
  }
  /* Parlay. groups: independent units, each {win, push} = P(all its legs win), P(none lose but not all win).
     A single leg is a group {win:p, push:q}. Same-game legs must come in as ONE group priced jointly
     (the engine's simulation); multiplying them is the independence error this function never does by itself.
     Same convention as custom_parlay: a partial push is treated as a refund (conservative: books re-price
     the remaining legs, which pays at least the stake back). */
  function combineGroups(groups) {
    let win = 1, noLoss = 1;
    for (const g of groups) { win *= g.win; noLoss *= g.win + g.push; }
    const push = Math.max(0, noLoss - win);
    return { win, push, noLoss, loss: 1 - noLoss };
  }
  function parlayDecimal(decimals) { return decimals.reduce((a, d) => a * d, 1); }
  function parlay(legsDec, groups, stake) {
    const dec = parlayDecimal(legsDec);
    const c = combineGroups(groups);
    const ev = c.win * dec + c.push - 1;
    return { decimal: dec, american: decimalToAmerican(dec), win: c.win, push: c.push, loss: c.loss,
             fairDecimal: c.win > 0 ? (1 - c.push) / c.win : Infinity,
             ev, evStake: stake * ev, payout: stake * dec, profit: stake * (dec - 1) };
  }
  /* Hedge an open bet (stake S at decimal D1) with the other side at decimal D2. */
  function hedge(S, D1, D2) {
    const equal = (S * D1) / D2;                       // same net result either way
    const breakEvenH = S / (D2 - 1);                   // if the original loses, the hedge returns its stake
    return {
      equal: { stake: equal, net: S * D1 - S - equal },
      breakEven: { stake: breakEvenH, netIfOriginalWins: S * (D1 - 1) - breakEvenH, netIfHedgeWins: 0 },
      custom: (H) => ({ stake: H, netIfOriginalWins: S * (D1 - 1) - H, netIfHedgeWins: H * (D2 - 1) - S }),
    };
  }
  // Fair cash-out value of a ticket that pays `potentialPayout` if it still wins with probability p.
  const cashOutFair = (potentialPayout, p) => potentialPayout * p;
  /* One straight bet, everything the calculator shows. oppDec optional (two-way no-vig needs both sides). */
  function singleBet({ dec, oppDec = null, p = null, push = 0, stake = 0, bankroll = 0, cfg = null }) {
    const out = { decimal: dec, american: decimalToAmerican(dec), americanExact: decimalToAmericanExact(dec), fraction: decimalToFraction(dec),
                  implied: 1 / dec, breakEven: breakEven(dec, push), payout: payout(stake, dec), profit: profit(stake, dec) };
    if (oppDec) {
      const nv = noVig(dec, oppDec);
      out.noVig = { p: nv.a, other: nv.b, hold: nv.hold, overround: nv.overround, fairAmerican: decimalToAmerican(1 / nv.a) };
    }
    if (p !== null && p > 0 && p < 1) {
      out.odin = { p, push, fairAmerican: (1 - push) / p > 1 ? fairAmerican(p, push) : null };
      out.edge = out.noVig ? p - out.noVig.p : null;
      out.evPerDollar = evPerDollar(p, dec, push);
      out.evStake = stake * out.evPerDollar;
      if (cfg) out.kelly = kelly(p, push, dec, bankroll, cfg);
    }
    return out;
  }
  /* A parlay slip. legs: [{gameKey, dec, p, push, market_p}]; joint: {gameKey: {win, push}} for games with 2+ legs
     (the engine's simulation joint). Same-game legs are never multiplied together. */
  function slipMath(legs, joint, stake, bankroll, cfg) {
    const byGame = new Map();
    for (const l of legs) { if (!byGame.has(l.gameKey)) byGame.set(l.gameKey, []); byGame.get(l.gameKey).push(l); }
    const groups = []; let computable = true, sameGame = false;
    for (const [k, ls] of byGame) {
      if (ls.length === 1) groups.push({ win: ls[0].p, push: ls[0].push || 0 });
      else { sameGame = true; const j = joint && joint[k]; if (j && isNum(j.win)) groups.push({ win: j.win, push: j.push || 0 }); else computable = false; }
    }
    const dec = parlayDecimal(legs.map((l) => l.dec));
    const out = { legs: legs.length, games: byGame.size, sameGame, decimal: dec, american: decimalToAmerican(dec), odin: null, market: null,
                  ev: null, evStake: null, payout: null, profit: null, kelly: null };
    if (computable && legs.every((l) => isNum(l.p))) {
      const c = combineGroups(groups);
      out.odin = { win: c.win, push: c.push, loss: c.loss, fairDecimal: (1 - c.push) / c.win, fairAmerican: decimalToAmerican((1 - c.push) / c.win) };
    }
    if (!sameGame) {
      out.payout = payout(stake, dec); out.profit = profit(stake, dec);
      if (legs.every((l) => isNum(l.market_p))) out.market = legs.reduce((a, l) => a * l.market_p, 1);
      if (out.odin) {
        out.ev = out.odin.win * dec + out.odin.push - 1; out.evStake = stake * out.ev;
        if (cfg) out.kelly = kelly(out.odin.win, out.odin.push, dec, bankroll, cfg);
      }
    }
    return out;
  }
  return { singleBet, slipMath, americanToDecimal, decimalToAmerican, decimalToAmericanExact, americanToFraction, decimalToFraction, fractionToDecimal,
           parseOdds, impliedProbability, breakEven, noVig, fairDecimal, fairAmerican, evPerDollar, payout, profit, kelly, round2,
           combineGroups, parlayDecimal, parlay, hedge, cashOutFair };
});
