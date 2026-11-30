/**
 * mock-data.js — Realistic crypto OHLCV data generator
 */

// ── Random walk OHLCV generator ───────────────────────────
const BASE_PRICES = { 'BTC/USDT': 97400, 'ETH/USDT': 3620, 'SOL/USDT': 198 };
const VOLATILITY  = { 'BTC/USDT': 0.012, 'ETH/USDT': 0.016, 'SOL/USDT': 0.022 };

export function generateOHLCV(pair, timeframe, count = 120) {
  const vol  = VOLATILITY[pair] ?? 0.015;
  const tf   = { '1H': 3600, '4H': 14400, '1D': 86400, '1W': 604800, '1M': 2592000 }[timeframe] ?? 3600;
  const now  = Math.floor(Date.now() / 1000);
  const bars = [];
  let   price = BASE_PRICES[pair] ?? 1000;

  for (let i = count; i >= 0; i--) {
    const time  = now - i * tf;
    const open  = price;
    const moves = Array.from({ length: 4 }, () => (Math.random() - 0.5) * 2 * vol);
    const high  = open * (1 + Math.max(0, ...moves));
    const low   = open * (1 + Math.min(0, ...moves));
    const close = open * (1 + moves[moves.length - 1]);
    const volume = price * (500 + Math.random() * 1500);
    bars.push({ time, open: +open.toFixed(2), high: +high.toFixed(2), low: +low.toFixed(2), close: +close.toFixed(2), value: +volume.toFixed(0) });
    price = close;
  }
  return bars;
}

// ── Current prices (simulated) ────────────────────────────
export function getCurrentPrices() {
  return Object.entries(BASE_PRICES).map(([pair, base]) => {
    const change = (Math.random() - 0.48) * 3.2;
    const price  = base * (1 + change / 100);
    return { pair, price: +price.toFixed(2), change: +change.toFixed(2) };
  });
}
