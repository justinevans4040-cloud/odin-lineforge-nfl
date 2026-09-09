function calculateParlayReturn(stakeInput, decimalPayoutInput) {
  const stake = Number(stakeInput);
  const decimalPayout = Number(decimalPayoutInput);
  if (!Number.isFinite(stake) || stake <= 0 || !Number.isFinite(decimalPayout) || decimalPayout <= 0) {
    return {valid: false, totalReturn: 0, profit: 0};
  }
  const totalReturn = Math.round(stake * decimalPayout * 100) / 100;
  const profit = Math.round((totalReturn - stake) * 100) / 100;
  return {valid: true, totalReturn, profit};
}

function americanToDecimal(priceInput) {
  const price = Number(priceInput);
  if (!Number.isFinite(price) || price === 0) return null;
  return price > 0 ? 1 + price / 100 : 1 + 100 / Math.abs(price);
}

function decimalToAmerican(decimalInput) {
  const decimal = Number(decimalInput);
  if (!Number.isFinite(decimal) || decimal <= 1) return null;
  return Math.round(decimal >= 2 ? (decimal - 1) * 100 : -100 / (decimal - 1));
}

function combineAmericanPrices(prices) {
  if (!Array.isArray(prices) || prices.length < 2 || prices.length > 6) {
    return {valid: false, legCount: Array.isArray(prices) ? prices.length : 0, decimalPayout: 0, americanPrice: null};
  }
  const decimals = prices.map(americanToDecimal);
  if (decimals.some(value => value === null)) {
    return {valid: false, legCount: prices.length, decimalPayout: 0, americanPrice: null};
  }
  const rawPayout = decimals.reduce((product, value) => product * value, 1);
  const decimalPayout = Math.round(rawPayout * 10000) / 10000;
  return {
    valid: true,
    legCount: prices.length,
    decimalPayout,
    americanPrice: decimalToAmerican(rawPayout),
  };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {americanToDecimal, calculateParlayReturn, combineAmericanPrices, decimalToAmerican};
}
