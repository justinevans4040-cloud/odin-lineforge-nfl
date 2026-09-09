const $ = (id) => document.getElementById(id);
let running = false;
const CUSTOM_PARLAY_MIN_LEGS = 2;
const CUSTOM_PARLAY_MAX_LEGS = 6;
const MAX_SAVED_PARLAYS = 20;
const SAVED_PARLAYS_STORAGE_KEY = "odin:nfl:saved-parlays:v1";
let latestSingles = [];
let customParlayIds = [];
let customParlayMessage = "";
let customParlayQuote = null;
let customParlayRequest = 0;
const calculatorStakes = new Map();
const openCalculatorIds = new Set();
let savedParlays = [];
let savedParlayWeek = "";

function esc(input) {
  return String(input ?? "").replace(/[&<>'"]/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"})[ch]);
}

function prettyTime(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleString();
}

function value(obj, keys, fallback = "—") {
  for (const key of keys) if (obj && obj[key] !== undefined && obj[key] !== null) return obj[key];
  return fallback;
}

function pct(input) {
  const number = Number(input);
  return Number.isFinite(number) ? `${(number * 100).toFixed(1)}%` : "—";
}

function singleId(item, index = 0) {
  return String(item?.pick_id || item?.decision_id || `${item?.game_id || "game"}:${item?.pick_type || "pick"}:${item?.selection || index}`);
}

function singleSelection(item) {
  return value(item, ["label", "selection", "pick", "bet"]);
}

function empty(kind) {
  return `<div class="empty"><strong>NO PICKS</strong><span>ODIN has no ${kind} right now.</span></div>`;
}

function money(input) {
  const number = Number(input);
  return Number.isFinite(number) ? `$${number.toFixed(2)}` : "$0.00";
}

function calculatorMarkup(key, americanOdds) {
  const price = Number(americanOdds);
  if (!Number.isFinite(price) || price === 0) return "";
  const stake = calculatorStakes.get(key) || "";
  const result = calculateParlayReturn(stake, americanToDecimal(price));
  return `<details class="bet-calculator"${openCalculatorIds.has(key) ? " open" : ""} data-calculator="${esc(key)}" data-american-odds="${price}"><summary>PAYOFF CALCULATOR</summary><label>BET AMOUNT</label><div class="stake-field"><span>$</span><input data-calculator-stake inputmode="decimal" type="number" min="0" step="0.01" placeholder="0.00" value="${esc(stake)}" aria-label="Bet amount"></div><div class="return-grid"><div><small>TOTAL PAYOUT</small><strong data-calculator-payout>${money(result.totalReturn)}</strong></div><div><small>PROFIT</small><strong data-calculator-profit>${money(result.profit)}</strong></div></div></details>`;
}

function rememberOpenCalculators() {
  openCalculatorIds.clear();
  document.querySelectorAll("details[data-calculator][open]").forEach(calculator => {
    openCalculatorIds.add(calculator.dataset.calculator || "");
  });
}

function parlayWeekKey(input = new Date()) {
  const date = new Date(input);
  if (Number.isNaN(date.getTime())) throw new Error("Invalid parlay week date");
  date.setHours(0, 0, 0, 0);
  date.setDate(date.getDate() - ((date.getDay() + 5) % 7));
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function persistSavedParlays() {
  try {
    localStorage.setItem(SAVED_PARLAYS_STORAGE_KEY, JSON.stringify({
      week: savedParlayWeek,
      parlays: savedParlays,
    }));
    return true;
  } catch {
    return false;
  }
}

function loadSavedParlays(input = new Date()) {
  const currentWeek = parlayWeekKey(input);
  let stored = null;
  try {
    stored = JSON.parse(localStorage.getItem(SAVED_PARLAYS_STORAGE_KEY) || "null");
  } catch {
    stored = null;
  }
  savedParlayWeek = currentWeek;
  if (!stored || stored.week !== currentWeek || !Array.isArray(stored.parlays)) {
    savedParlays = [];
    persistSavedParlays();
    return;
  }
  savedParlays = stored.parlays.filter(item =>
    item && typeof item.id === "string" && Array.isArray(item.legs) &&
    Number.isFinite(Number(item.odin_probability)) && Number.isFinite(Number(item.odin_odds))
  ).slice(0, MAX_SAVED_PARLAYS);
}

function renderSavedParlays() {
  rememberOpenCalculators();
  $("savedParlayCount").textContent = String(savedParlays.length);
  $("savedParlayCards").innerHTML = savedParlays.length
    ? savedParlays.map(item => {
        const odds = Number(item.odin_odds);
        const savedAt = prettyTime(item.saved_at);
        const legs = item.legs.map(leg => `<li><b>${esc(leg.selection)}</b><span>${esc(leg.matchup)} · ${esc(leg.pick_type)}</span></li>`).join("");
        return `<article class="saved-parlay-card"><header><div><small>SAVED ${esc(savedAt)}</small><h4>${item.legs.length}-Pick Parlay</h4></div><button data-saved-delete="${esc(item.id)}">DELETE</button></header><div class="saved-parlay-numbers"><div><small>ODIN PROBABILITY</small><strong>${esc(pct(item.odin_probability))}</strong></div><div><small>ODIN ODDS</small><strong>${odds > 0 ? "+" : ""}${esc(odds)}</strong></div></div><ol>${legs}</ol>${calculatorMarkup(`saved:${item.id}`, odds)}</article>`;
      }).join("")
    : `<p class="saved-parlay-empty">Build a parlay and save it here to compare with your other picks.</p>`;
}

function saveCustomParlay() {
  if (!customParlayQuote?.valid || customParlayIds.length < CUSTOM_PARLAY_MIN_LEGS) return;
  if (savedParlays.length >= MAX_SAVED_PARLAYS) {
    customParlayMessage = "You can save up to 20 parlays each week. Delete one to save another.";
    renderCustomParlay();
    return;
  }
  const selected = customParlayIds.map(id => latestSingles.find((item, index) => singleId(item, index) === id)).filter(Boolean);
  if (selected.length !== customParlayIds.length) return;
  const id = globalThis.crypto?.randomUUID?.() || `parlay-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  savedParlays.unshift({
    id,
    saved_at: new Date().toISOString(),
    odin_probability: Number(customParlayQuote.odin_probability),
    odin_odds: Number(customParlayQuote.odin_odds),
    legs: selected.map(item => ({
      selection: singleSelection(item),
      matchup: item.away && item.home ? `${item.away} @ ${item.home}` : String(item.game_id || ""),
      pick_type: String(item.pick_type || "Pick"),
    })),
  });
  if (!persistSavedParlays()) {
    savedParlays.shift();
    customParlayMessage = "This browser could not save another parlay.";
    renderCustomParlay();
    return;
  }
  renderSavedParlays();
  renderCustomParlay();
}

function updateCalculator(calculator, rawStake) {
  const key = calculator.dataset.calculator || "";
  const stake = String(rawStake ?? "");
  calculatorStakes.set(key, stake);
  const result = calculateParlayReturn(stake, americanToDecimal(calculator.dataset.americanOdds));
  calculator.querySelector("[data-calculator-payout]").textContent = money(result.totalReturn);
  calculator.querySelector("[data-calculator-profit]").textContent = money(result.profit);
}

function betRow(p, index) {
  const selection = singleSelection(p);
  const prob = value(p, ["odin_probability", "model_probability", "probability", "win_probability"]);
  const id = singleId(p, index);
  const selected = customParlayIds.includes(id);
  const atLimit = customParlayIds.length >= CUSTOM_PARLAY_MAX_LEGS;
  const disabled = !selected && atLimit;
  const reason = atLimit ? "Six-leg maximum" : "";
  const odinPrice = Number(p.odin_odds);
  return `<section class="bet-row${selected ? " selected-pick" : ""}"><div class="bet-heading"><small>${esc(p.pick_type || "Pick")}</small><strong>${esc(selection)}</strong></div><dl><div><dt>ODIN probability</dt><dd>${esc(pct(prob))}</dd></div><div><dt>ODIN odds</dt><dd>${odinPrice > 0 ? "+" : ""}${esc(Number.isFinite(odinPrice) ? odinPrice : "—")}</dd></div></dl>${calculatorMarkup(`single:${id}`, odinPrice)}<button class="custom-add${selected ? " selected" : ""}" data-custom-add="${esc(id)}"${disabled ? " disabled" : ""}>${selected ? "REMOVE" : "ADD TO YOUR PARLAY"}</button>${reason && !selected ? `<p class="button-note">${esc(reason)}</p>` : ""}</section>`;
}

function gameCard(picks) {
  const first = picks[0] || {};
  const matchup = first.away && first.home ? `${first.away} @ ${first.home}` : value(first, ["matchup", "game", "game_id"]);
  const awayScore = Number(first.expected_away_score);
  const homeScore = Number(first.expected_home_score);
  const homeSpread = Number(first.odin_home_spread);
  const total = Number(first.odin_total);
  const projected = Number.isFinite(awayScore) && Number.isFinite(homeScore)
    ? `${first.away} ${awayScore.toFixed(1)} · ${first.home} ${homeScore.toFixed(1)}`
    : "—";
  const projection = Number.isFinite(homeSpread) && Number.isFinite(total)
    ? `${first.home} ${homeSpread > 0 ? "+" : ""}${homeSpread.toFixed(1)} · Total ${total.toFixed(1)}`
    : "—";
  const selected = picks.some((item, index) => customParlayIds.includes(singleId(item, index)));
  return `<article class="card game-card${selected ? " selected-game" : ""}"><header><h3>${esc(matchup)}</h3><p>Projected score: ${esc(projected)}</p><p>ODIN projection: ${esc(projection)}</p></header><div class="bet-list">${picks.map(betRow).join("")}</div></article>`;
}

function renderCustomParlay() {
  rememberOpenCalculators();
  const selected = customParlayIds.map(id => latestSingles.find((item, index) => singleId(item, index) === id)).filter(Boolean);
  $("parlayDock").hidden = selected.length === 0;
  $("parlayDockCount").textContent = String(selected.length);
  const needs = Math.max(0, CUSTOM_PARLAY_MIN_LEGS - selected.length);
  const legs = selected.length
    ? `<ol>${selected.map((item, index) => `<li><span><b>${esc(singleSelection(item))}</b><small>${esc(item.away && item.home ? `${item.away} @ ${item.home}` : item.game_id)} · ODIN ${esc(pct(item.odin_probability))}</small></span><button data-custom-remove="${esc(singleId(item, index))}">REMOVE</button></li>`).join("")}</ol>`
    : `<p class="custom-empty">Add any ODIN single pick.</p>`;
  const quote = customParlayQuote?.valid
    ? `<div class="custom-payout"><div><small>ODIN PROBABILITY</small><strong>${esc(pct(customParlayQuote.odin_probability))}</strong></div><div><small>ODIN ODDS</small><strong>${customParlayQuote.odin_odds > 0 ? "+" : ""}${esc(customParlayQuote.odin_odds)}</strong></div></div>${calculatorMarkup(`custom:${customParlayIds.join("|")}`, customParlayQuote.odin_odds)}<button class="custom-save" data-save-custom${savedParlays.length >= MAX_SAVED_PARLAYS ? " disabled" : ""}>${savedParlays.length >= MAX_SAVED_PARLAYS ? "20 PARLAYS SAVED" : "SAVE PARLAY"}</button>`
    : `<p class="custom-status">${needs ? `Add ${needs} more leg${needs === 1 ? "" : "s"} for ODIN's parlay math.` : selected.length >= 2 ? "Calculating with ODIN…" : ""}</p>`;
  $("customParlay").innerHTML = `<header><div><p class="kicker">2–6 PICKS</p><h3>Your Parlay</h3><p>Choose the picks you want.</p></div><div class="custom-count">${selected.length} / ${CUSTOM_PARLAY_MAX_LEGS}</div></header>${customParlayMessage ? `<p class="custom-message">${esc(customParlayMessage)}</p>` : ""}${legs}${quote}${selected.length ? `<button class="custom-clear" data-custom-clear>CLEAR PARLAY</button>` : ""}`;
}

async function requestCustomParlayQuote() {
  const requestId = ++customParlayRequest;
  customParlayQuote = null;
  customParlayMessage = "";
  renderCustomParlay();
  if (customParlayIds.length < CUSTOM_PARLAY_MIN_LEGS) return;
  const query = new URLSearchParams();
  customParlayIds.forEach(id => query.append("id", id));
  try {
    const response = await fetch(`/api/odin-parlay?${query}`, {cache: "no-store"});
    const data = await response.json();
    if (requestId !== customParlayRequest) return;
    if (!response.ok || !data.valid) throw new Error(data.error || "ODIN parlay calculation failed");
    customParlayQuote = data;
  } catch (error) {
    if (requestId !== customParlayRequest) return;
    customParlayMessage = String(error.message || error);
  }
  renderCustomParlay();
}

function renderSingles() {
  rememberOpenCalculators();
  const games = new Map();
  latestSingles.forEach(item => {
    const gameId = String(item.game_id || "unknown");
    if (!games.has(gameId)) games.set(gameId, []);
    games.get(gameId).push(item);
  });
  $("singleCards").innerHTML = games.size ? [...games.values()].map(gameCard).join("") : empty("single picks");
  renderCustomParlay();
  renderSavedParlays();
}

function toggleCustomParlay(id) {
  const selectedIndex = customParlayIds.indexOf(id);
  if (selectedIndex >= 0) {
    customParlayIds.splice(selectedIndex, 1);
    renderSingles();
    requestCustomParlayQuote();
    return;
  }
  const pick = latestSingles.find((item, index) => singleId(item, index) === id);
  if (!pick) return;
  if (customParlayIds.length >= CUSTOM_PARLAY_MAX_LEGS) customParlayMessage = "ODIN parlays are limited to six legs.";
  else {
    customParlayIds.push(id);
    customParlayMessage = "";
  }
  renderSingles();
  requestCustomParlayQuote();
}

function parlayCard(p, index) {
  const legs = Array.isArray(p.legs) ? p.legs : [];
  const label = value(p, ["label", "name", "ticket_name"], `ODIN ${legs.length}-leg pick`);
  const prob = value(p, ["odin_probability", "win_probability", "probability"]);
  const odinAmerican = Number(p.odin_odds);
  return `<article class="card"><h3>${esc(label)}</h3><dl><div><dt>Legs</dt><dd>${legs.length}</dd></div><div><dt>ODIN probability</dt><dd>${esc(pct(prob))}</dd></div><div><dt>ODIN odds</dt><dd>${odinAmerican > 0 ? "+" : ""}${esc(Number.isFinite(odinAmerican) ? odinAmerican : "—")}</dd></div></dl><p>${legs.map(x => esc(value(x,["selection","pick","label"],JSON.stringify(x)))).join(" · ")}</p>${calculatorMarkup(`published:${index}`, odinAmerican)}</article>`;
}

async function refresh() {
  try {
    const response = await fetch("/api/status", {cache: "no-store"});
    const data = await response.json();
    const report = data.report || {};
    const service = data.service || {};
    running = Boolean(service.active);
    $("engineState").textContent = running ? "RUNNING" : (service.result === "success" ? "READY" : String(service.state || "UNKNOWN").toUpperCase());
    $("run").disabled = running;
    $("run").textContent = running ? "ENGINE RUNNING…" : "RUN NFL ENGINE";
    $("model").textContent = report.model_version || "—";
    $("slate").textContent = report.week ? `${report.season_type || "NFL"} WEEK ${report.week}` : "—";
    $("sims").textContent = report.simulations_per_game ? Number(report.simulations_per_game).toLocaleString() : "—";
    $("generated").textContent = prettyTime(report.generated_at_local || report.generated_at_utc);
    $("games").textContent = String(report.game_count ?? "—");
    const singles = Array.isArray(report.singles) ? report.singles : [];
    const parlays = Array.isArray(report.parlays) ? report.parlays : [];
    latestSingles = singles;
    const currentIds = new Set(singles.map(singleId));
    customParlayIds = customParlayIds.filter(id => currentIds.has(id));
    $("singleCount").textContent = singles.length;
    $("parlayCount").textContent = parlays.length;
    $("publishedSingles").textContent = singles.length;
    $("publishedParlays").textContent = parlays.length;
    renderSingles();
    if (customParlayIds.length >= CUSTOM_PARLAY_MIN_LEGS) requestCustomParlayQuote();
    $("parlayCards").innerHTML = parlays.length ? parlays.map(parlayCard).join("") : empty("parlays", report.avoid_count);
    $("footerStatus").textContent = `${running ? "ODIN running" : "ODIN output loaded"} · ${prettyTime(data.server_time_utc)}`;
  } catch (error) {
    $("footerStatus").textContent = String(error);
  }
}

async function runEngine() {
  if (running) return;
  $("run").disabled = true;
  $("run").textContent = "STARTING…";
  try {
    const response = await fetch("/api/run", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
    const data = await response.json();
    if (!data.ok) throw new Error(data.error || "start failed");
    await refresh();
  } catch (error) {
    $("footerStatus").textContent = `Start failed: ${error}`;
    $("run").disabled = false;
    $("run").textContent = "RUN NFL ENGINE";
  }
}

document.querySelectorAll(".tabs button").forEach(button => button.addEventListener("click", () => {
  document.querySelectorAll(".tabs button,.view").forEach(el => el.classList.remove("active"));
  button.classList.add("active");
  $(button.dataset.tab).classList.add("active");
}));
$("run").addEventListener("click", runEngine);
$("refresh").addEventListener("click", refresh);
$("viewParlay").addEventListener("click", () => {
  document.querySelectorAll(".tabs button,.view").forEach(el => el.classList.remove("active"));
  document.querySelector('[data-tab="singles"]').classList.add("active");
  $("singles").classList.add("active");
  $("customParlay").scrollIntoView({behavior:"smooth", block:"start"});
});
$("singles").addEventListener("click", event => {
  const add = event.target.closest("[data-custom-add]");
  const remove = event.target.closest("[data-custom-remove]");
  if (add) toggleCustomParlay(add.dataset.customAdd);
  if (remove) toggleCustomParlay(remove.dataset.customRemove);
  if (event.target.closest("[data-save-custom]")) saveCustomParlay();
  const savedDelete = event.target.closest("[data-saved-delete]");
  if (savedDelete) {
    savedParlays = savedParlays.filter(item => item.id !== savedDelete.dataset.savedDelete);
    persistSavedParlays();
    renderSavedParlays();
    renderCustomParlay();
  }
  if (event.target.closest("[data-custom-clear]")) {
    customParlayIds = [];
    customParlayMessage = "";
    customParlayQuote = null;
    renderSingles();
  }
});
document.querySelector("main").addEventListener("input", event => {
  if (!event.target.matches("[data-calculator-stake]")) return;
  const calculator = event.target.closest("[data-calculator]");
  if (calculator) updateCalculator(calculator, event.target.value);
});
loadSavedParlays();
refresh();
setInterval(() => {
  if (!customParlayIds.length) refresh();
}, 60000);
setInterval(() => {
  const previousWeek = savedParlayWeek;
  loadSavedParlays();
  if (savedParlayWeek !== previousWeek) renderSavedParlays();
}, 60000);
