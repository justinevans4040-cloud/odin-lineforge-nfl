// Hand-computed expectations; run: node --test tests/
const test = require("node:test");
const assert = require("node:assert/strict");
const M = require("../static/odinmath.js");
const close = (a, b, tol = 1e-9, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg || ""} got ${a}, want ${b}`);
const CFG = { kelly_fraction: 0.25, max_bet_percent: 0.05 };

test("American -> decimal", () => {
  close(M.americanToDecimal(150), 2.5);          // 1 + 150/100
  close(M.americanToDecimal(-110), 1.9090909090909092); // 1 + 100/110
  close(M.americanToDecimal(-200), 1.5);
  close(M.americanToDecimal(100), 2.0);
  close(M.americanToDecimal(-100), 2.0);
  close(M.americanToDecimal(344), 4.44);
  assert.throws(() => M.americanToDecimal(50));
  assert.throws(() => M.americanToDecimal(0));
});
test("decimal -> American", () => {
  assert.equal(M.decimalToAmerican(2.5), 150);
  assert.equal(M.decimalToAmerican(1.5), -200);
  assert.equal(M.decimalToAmerican(1 + 100 / 110), -110);
  assert.equal(M.decimalToAmerican(2.0), 100);
  assert.equal(M.decimalToAmerican(3.644628099), 264); // 2.644628*100 = 264.46
  close(M.decimalToAmericanExact(1.8), -125);           // -100/0.8
  assert.throws(() => M.decimalToAmerican(1));
});
test("fractional", () => {
  assert.equal(M.americanToFraction(150).text, "3/2");
  assert.equal(M.americanToFraction(-110).text, "10/11");
  assert.equal(M.americanToFraction(-200).text, "1/2");
  assert.equal(M.americanToFraction(333).text, "333/100");
  assert.equal(M.americanToFraction(100).text, "1/1");
  assert.equal(M.americanToFraction(-125).text, "4/5");
  assert.equal(M.decimalToFraction(2.37).text, "137/100");
  assert.equal(M.decimalToFraction(1.5).text, "1/2");
  close(M.fractionToDecimal(5, 2), 3.5);
  close(M.fractionToDecimal(10, 11), 1.9090909090909092);
});
test("parseOdds", () => {
  close(M.parseOdds("-110"), 1.9090909090909092);
  close(M.parseOdds("+150"), 2.5);
  close(M.parseOdds("\u2212200"), 1.5);
  close(M.parseOdds("2.75"), 2.75);
  close(M.parseOdds("3/2"), 2.5);
  close(M.parseOdds("150", "american"), 2.5);
  close(M.parseOdds("1.91", "decimal"), 1.91);
  assert.throws(() => M.parseOdds("abc"));
});
test("implied probability and break-even", () => {
  close(M.impliedProbability(M.americanToDecimal(-110)), 110 / 210); // 0.5238095
  close(M.impliedProbability(2.5), 0.4);
  close(M.breakEven(2.5), 0.4);
  close(M.breakEven(4.44, 0.026128), (1 - 0.026128) / 4.44); // 0.219340
});
test("two-way no-vig", () => {
  const a = M.noVig(M.americanToDecimal(-110), M.americanToDecimal(-110));
  close(a.a, 0.5); close(a.b, 0.5); close(a.overround, 2 * 110 / 210 - 1); // 0.047619
  // -150 / +130: 0.6 and 0.4347826 -> sum 1.0347826
  const b = M.noVig(M.americanToDecimal(-150), M.americanToDecimal(130));
  close(b.a, 0.6 / 1.0347826086956522, 1e-12);   // 0.579832
  close(b.a, 0.5798319327731093, 1e-12);
  close(b.overround, 0.0347826086956522, 1e-12);
  close(b.a + b.b, 1, 1e-15);
});
test("fair price (engine custom_parlay.fair_american)", () => {
  assert.equal(M.fairAmerican(0.5), 100);
  assert.equal(M.fairAmerican(0.6), -150);          // 1/0.6 = 1.6667 -> -100/0.6667
  assert.equal(M.fairAmerican(0.25), 300);
  assert.equal(M.fairAmerican(0.2673487299897582, 0.026128), 264); // engine report TEN odin_fair_american
  close(M.fairDecimal(0.45, 0.1), 2.0);              // (1-0.1)/0.45
});
test("EV, payout, profit", () => {
  const d = M.americanToDecimal(-110);
  close(M.evPerDollar(0.55, d), 0.55 * (100 / 110) - 0.45);  // 0.05
  close(M.evPerDollar(0.55, d), 0.05, 1e-12);
  close(M.evPerDollar(0.5, 2.0), 0);
  close(M.evPerDollar(0.45, 2.0, 0.1), 0.45 - 0.45);        // push refunds: 0
  close(M.evPerDollar(0.2673487299897582, 4.44, 0.026128), 0.2131563611545264, 1e-6); // engine report TEN ev
  close(M.payout(100, 2.5), 250); close(M.profit(100, 2.5), 150);
  close(M.payout(110, d), 210, 1e-9); close(M.profit(110, d), 100, 1e-9);
});
test("quarter-Kelly with 5% cap (engine kelly_stake)", () => {
  const d = M.americanToDecimal(-110);
  // b=0.90909, full=(0.90909*0.55-0.45)/0.90909 = 0.055 ; quarter = 0.01375 ; $1000 -> $13.75
  const k = M.kelly(0.55, 0, d, 1000, CFG);
  close(k.full, 0.055, 1e-12); close(k.fraction, 0.01375, 1e-12); assert.equal(k.stake, 13.75); assert.equal(k.capped, false);
  // p=0.7 even money: full=0.4, quarter=0.1 -> capped at 5% -> $50
  const c = M.kelly(0.7, 0, 2.0, 1000, CFG);
  close(c.full, 0.4); assert.equal(c.stake, 50); assert.equal(c.capped, true);
  // negative edge -> no stake
  const n = M.kelly(0.45, 0, 2.0, 1000, CFG);
  close(n.full, -0.1); assert.equal(n.stake, 0);
  // push: p=0.5, push=0.1, even: q=0.4, full=(0.5-0.4)/1=0.1, quarter .025 -> $25
  const p = M.kelly(0.5, 0.1, 2.0, 1000, CFG);
  close(p.full, 0.1, 1e-12); assert.equal(p.stake, 25);
  // editable bankroll
  assert.equal(M.kelly(0.55, 0, d, 2500, CFG).stake, 34.38); // 2500*0.01375 = 34.375, an exact tie -> Python half-even gives 34.38
});
test("round2 matches Python round(x, 2)", () => {
  assert.equal(M.round2(0.125), 0.12);  // exact tie -> even
  assert.equal(M.round2(0.375), 0.38);
  assert.equal(M.round2(2.675), 2.67);  // binary value is 2.67499999...
  assert.equal(M.round2(13.75), 13.75);
});
test("parlay: independent legs", () => {
  const d = M.americanToDecimal(-110);
  const r = M.parlay([d, d], [{ win: 0.55, push: 0 }, { win: 0.55, push: 0 }], 10);
  close(r.decimal, (21 / 11) ** 2, 1e-12);           // 3.6446281
  assert.equal(r.american, 264);                     // +264.46 -> 264
  close(r.win, 0.3025, 1e-12);
  close(r.ev, 0.3025 * (21 / 11) ** 2 - 1, 1e-12);   // 0.102500
  close(r.ev, 0.1025, 1e-9);
  close(r.evStake, 1.025, 1e-9);
  close(r.payout, 36.446280991735534, 1e-9); close(r.profit, 26.446280991735534, 1e-9);
  close(r.fairDecimal, 1 / 0.3025, 1e-12);           // product of leg fair decimals (1/0.55)^2
});
test("parlay: pushes follow engine convention (refund)", () => {
  // leg1 p=.5 q=.1, leg2 p=.5 q=0 -> win=.25, noLoss=.6*.5=.3, push=.05
  const g = M.combineGroups([{ win: 0.5, push: 0.1 }, { win: 0.5, push: 0 }]);
  close(g.win, 0.25); close(g.push, 0.05, 1e-12); close(g.loss, 0.7, 1e-12);
  const r = M.parlay([2, 2], [{ win: 0.5, push: 0.1 }, { win: 0.5, push: 0 }], 100);
  close(r.ev, 0.25 * 4 + 0.05 - 1, 1e-12);           // 0.05
  close(r.fairDecimal, 0.95 / 0.25, 1e-12);          // 3.8 = engine (1-push)/win
});
test("parlay: same-game legs enter as one jointly-priced group", () => {
  // e.g. engine simulation says the two same-game legs hit together 30% (not .55*.55)
  const r = M.parlay([1.9, 1.9, 2.0], [{ win: 0.30, push: 0.02 }, { win: 0.5, push: 0 }], 10);
  close(r.win, 0.15, 1e-12); close(r.push, 0.32 * 0.5 - 0.15, 1e-12);
});
test("hedge and cash-out", () => {
  // $100 at +300 (4.0), hedge at -150 (1.6667)
  const D2 = M.americanToDecimal(-150);
  const h = M.hedge(100, 4.0, D2);
  close(h.equal.stake, 240, 1e-9); close(h.equal.net, 60, 1e-9);
  close(h.equal.stake * (D2 - 1) - 100, 60, 1e-9);   // hedge side wins: same $60
  close(h.breakEven.stake, 150, 1e-9); close(h.breakEven.netIfOriginalWins, 150, 1e-9);
  const c = h.custom(200);
  close(c.netIfOriginalWins, 100, 1e-9); close(c.netIfHedgeWins, 200 * (2 / 3) - 100, 1e-9); // 33.33
  close(M.cashOutFair(400, 0.6), 240);
});

test("singleBet: -110 vs -110, ODIN 55%, $110 stake, $1000 bankroll", () => {
  const d = M.americanToDecimal(-110);
  const r = M.singleBet({ dec: d, oppDec: d, p: 0.55, push: 0, stake: 110, bankroll: 1000, cfg: CFG });
  assert.equal(r.american, -110); assert.equal(r.fraction.text, "10/11");
  close(r.implied, 0.5238095238095238, 1e-12); close(r.breakEven, 0.5238095238095238, 1e-12);
  close(r.noVig.p, 0.5, 1e-12); assert.equal(r.noVig.fairAmerican, 100); close(r.noVig.hold, 1 - 1 / (220 / 210), 1e-12); // 4.545%
  close(r.edge, 0.05, 1e-12);
  close(r.evPerDollar, 0.05, 1e-12); close(r.evStake, 5.5, 1e-9);
  close(r.payout, 210, 1e-9); close(r.profit, 100, 1e-9);
  assert.equal(r.kelly.stake, 13.75); assert.equal(r.odin.fairAmerican, -122); // 1/0.55 = 1.81818 -> -100/0.81818 = -122.2
});
test("singleBet: engine pick TEN ML +344 (report 2026-REG-week-11)", () => {
  // fair .2673487299897582, push .026128, engine ev .2131563611545264, odin_fair_american 264
  const r = M.singleBet({ dec: M.americanToDecimal(344), p: 0.2673487299897582, push: 0.026128, stake: 100, bankroll: 1000, cfg: CFG });
  close(r.evPerDollar, 0.2131563611545264, 1e-6); assert.equal(r.odin.fairAmerican, 264);
  close(r.breakEven, (1 - 0.026128) / 4.44, 1e-12);
  // b=3.44, q=1-.26735-.026128=.70652 ; full=(3.44*.267349-.706523)/3.44 = .061964 ; quarter=.015491 -> $15.49
  close(r.kelly.full, (3.44 * 0.2673487299897582 - (1 - 0.2673487299897582 - 0.026128)) / 3.44, 1e-12);
  assert.equal(r.kelly.stake, 15.49);
  assert.equal(r.fraction.text, "86/25");   // 344/100 reduced
  assert.equal(r.noVig, undefined);          // no opposite price given
});
test("slipMath: independent 2-leg slip", () => {
  const d = M.americanToDecimal(-110);
  const legs = [{ gameKey: "a", dec: d, p: 0.55, push: 0, market_p: 0.5 }, { gameKey: "b", dec: d, p: 0.55, push: 0, market_p: 0.5 }];
  const r = M.slipMath(legs, {}, 10, 1000, CFG);
  assert.equal(r.sameGame, false); close(r.decimal, 3.6446280991735534, 1e-12); assert.equal(r.american, 264);
  close(r.odin.win, 0.3025, 1e-12); close(r.market, 0.25, 1e-12);
  close(r.ev, 0.1025, 1e-9); close(r.evStake, 1.025, 1e-9); close(r.payout, 36.446280991735534, 1e-9);
  assert.equal(r.odin.fairAmerican, 231);  // 1/.3025 = 3.30579 -> +230.58 -> 231
  // Kelly reference: b=2.64463, full=(2.64463*.3025-.6975)/2.64463 = .038750 ; quarter .0096875 -> $9.69
  close(r.kelly.full, (2.6446280991735534 * 0.3025 - 0.6975) / 2.6446280991735534, 1e-12);
  assert.equal(r.kelly.stake, 9.69);
});
test("slipMath: same-game legs use the joint, never the product, and hide product-price EV", () => {
  const legs = [{ gameKey: "g1", dec: 1.9, p: 0.55, push: 0, market_p: 0.5 }, { gameKey: "g1", dec: 2.0, p: 0.6, push: 0, market_p: 0.5 },
                { gameKey: "g2", dec: 2.0, p: 0.5, push: 0.1, market_p: 0.48 }];
  const noJoint = M.slipMath(legs, {}, 10, 1000, CFG);
  assert.equal(noJoint.sameGame, true); assert.equal(noJoint.odin, null); assert.equal(noJoint.ev, null); assert.equal(noJoint.payout, null);
  const r = M.slipMath(legs, { g1: { win: 0.40, push: 0 } }, 10, 1000, CFG);
  close(r.odin.win, 0.40 * 0.5, 1e-12);                  // not .55*.6*.5 = .165
  close(r.odin.push, 0.40 * 0.6 - 0.20, 1e-12);          // noLoss .4*.6=.24 -> push .04
  close(r.odin.fairDecimal, (1 - 0.04) / 0.20, 1e-12);   // 4.8 -> +380
  assert.equal(r.odin.fairAmerican, 380);
  assert.equal(r.ev, null); assert.equal(r.market, null); assert.equal(r.kelly, null);
});

 test("even money uses positive American odds", () => { assert.equal(M.decimalToAmerican(2), 100); assert.equal(M.decimalToAmerican(1.999), 100); });
