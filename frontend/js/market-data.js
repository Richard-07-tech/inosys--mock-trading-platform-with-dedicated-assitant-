/**
 * market-data.js – Live market-data client for VAULT Terminal.
 *
 * Talks exclusively to our backend (/api/market/* and /ws/market).
 * Never connects directly to external exchanges or FX providers.
 */

const _pairsMap = new Map();
let _pairsList = [];
let _activeSymbol = 'BTC/INR';
let _activeTimeframe = '1h';
let _currentBook = { asks: [], bids: [], spread: 0, midPrice: 0 };
let _currentTrades = [];
let _feedMeta = {
  mode: 'live',
  status: 'reconnecting',
  fxRate: 86.0,
  fxSource: 'CoinGecko',
  fxUpdatedAt: null,
  lastEventTsMs: 0,
  lastLatencyMs: null,
};

let _ws = null;
let _wsReconnectTimer = null;
let _wsAttempt = 0;
let _listeners = new Set();

function _decimalsForTick(tick) {
  if (!tick || tick >= 1) return 2;
  const d = Math.round(-Math.log10(tick));
  return Math.max(2, Math.min(8, d));
}

export function formatPrice(val, quote = 'INR', tick = 1) {
  if (val == null || Number.isNaN(val)) return '—';
  const num = Number(val);
  const abs = Math.abs(num);
  let decimals = _decimalsForTick(tick);
  if (abs >= 100) decimals = 2;
  else if (abs >= 1) decimals = Math.min(decimals, 4);

  if (quote === 'INR') {
    return '₹' + num.toLocaleString('en-IN', {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }
  return num.toLocaleString('en-US', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

export function formatQty(val, step = 0.0001) {
  if (val == null || Number.isNaN(val)) return '—';
  const decimals = !step || step >= 1 ? 0 : Math.min(6, Math.max(0, Math.round(-Math.log10(step))));
  return Number(val).toFixed(decimals);
}

function _emit(event) {
  for (const fn of _listeners) {
    try {
      fn(event);
    } catch {
      // ignore listener errors
    }
  }
}

function _updateMetaFromPayload(data) {
  if (!data) return;
  if (data.mode) _feedMeta.mode = data.mode;
  if (data.status) _feedMeta.status = data.status;
  if (data.fxRate != null) _feedMeta.fxRate = Number(data.fxRate);
  if (data.fxSource) _feedMeta.fxSource = data.fxSource;
  if (data.fxUpdatedAt !== undefined) _feedMeta.fxUpdatedAt = data.fxUpdatedAt;
  if (data.lastEventTsMs) _feedMeta.lastEventTsMs = data.lastEventTsMs;
}

export function getFeedMeta() {
  return { ..._feedMeta };
}

export async function loadPairs() {
  const res = await fetch('/api/market/pairs', { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  _updateMetaFromPayload(data);
  _pairsList = Array.isArray(data.pairs) ? data.pairs : [];
  _pairsMap.clear();
  for (const p of _pairsList) {
    _pairsMap.set(p.symbol, p);
  }
  return _pairsList;
}

export function getPairs() {
  return _pairsList.slice();
}

export function getPair(symbol) {
  return _pairsMap.get(symbol) || _pairsList[0] || {
    symbol,
    base: symbol.split('/')[0] || 'BTC',
    quote: symbol.split('/')[1] || 'INR',
    lastPrice: 0,
    changePct: 0,
    high24h: 0,
    low24h: 0,
    volBase: 0,
    volQuote: 0,
    tick: 0.01,
    step: 0.0001,
    converted: symbol.endsWith('/INR'),
  };
}

export async function getCandles(symbol, timeframe = '1h') {
  const qs = new URLSearchParams({ symbol, timeframe });
  const res = await fetch(`/api/market/candles?${qs}`, { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  _updateMetaFromPayload(data);
  return Array.isArray(data.candles) ? data.candles : [];
}

export async function loadSnapshot(symbol, timeframe = '1h') {
  const qs = new URLSearchParams({ symbol, timeframe });
  const res = await fetch(`/api/market/snapshot?${qs}`, { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  _updateMetaFromPayload(data);
  if (data.pair) {
    _pairsMap.set(data.pair.symbol, data.pair);
    const idx = _pairsList.findIndex((p) => p.symbol === data.pair.symbol);
    if (idx >= 0) _pairsList[idx] = data.pair;
  }
  if (data.orderbook) _currentBook = data.orderbook;
  if (Array.isArray(data.trades)) _currentTrades = data.trades;
  return data;
}

export function getOrderBook(_symbol, grouping = 1, depth = 12) {
  const asksRaw = _currentBook.asks || [];
  const bidsRaw = _currentBook.bids || [];

  const groupRows = (rows, isAsk) => {
    if (!grouping || grouping <= 0) return rows.slice(0, depth);
    const map = new Map();
    for (const r of rows) {
      const bucket = isAsk
        ? Math.ceil(r.price / grouping) * grouping
        : Math.floor(r.price / grouping) * grouping;
      const prev = map.get(bucket) || 0;
      map.set(bucket, prev + r.qty);
    }
    const entries = [...map.entries()].map(([price, qty]) => ({ price, qty, total: 0 }));
    entries.sort((a, b) => (isAsk ? a.price - b.price : b.price - a.price));
    return entries.slice(0, depth);
  };

  // Only apply coarse grouping if grouping is larger than natural tick
  const pair = getPair(_activeSymbol);
  const useGroup = grouping > (pair.tick || 0.01) * 5 && pair.lastPrice > grouping * 5;
  const asks = (useGroup ? groupRows(asksRaw, true) : asksRaw.slice(0, depth)).map((r) => ({ ...r }));
  const bids = (useGroup ? groupRows(bidsRaw, false) : bidsRaw.slice(0, depth)).map((r) => ({ ...r }));

  let cumA = 0;
  for (const a of asks) {
    cumA += a.qty;
    a.total = a.price * cumA;
  }
  let cumB = 0;
  for (const b of bids) {
    cumB += b.qty;
    b.total = b.price * cumB;
  }
  const maxTotal = Math.max(
    asks.length ? asks[asks.length - 1].total : 1,
    bids.length ? bids[bids.length - 1].total : 1,
    1,
  );
  for (const a of asks) a.depthPct = Math.min(100, (a.total / maxTotal) * 100);
  for (const b of bids) b.depthPct = Math.min(100, (b.total / maxTotal) * 100);

  return {
    asks: asks.reverse(),
    bids,
    spread: _currentBook.spread || 0,
    midPrice: _currentBook.midPrice || pair.lastPrice || 0,
  };
}

export function getTrades(_symbol) {
  return _currentTrades.slice(0, 30);
}

function _connectWs() {
  if (_ws && (_ws.readyState === WebSocket.OPEN || _ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  if (_wsReconnectTimer) {
    clearTimeout(_wsReconnectTimer);
    _wsReconnectTimer = null;
  }

  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const qs = new URLSearchParams({ symbol: _activeSymbol, timeframe: _activeTimeframe });
  const url = `${proto}//${window.location.host}/ws/market?${qs}`;

  const ws = new WebSocket(url);
  _ws = ws;

  ws.onopen = () => {
    _wsAttempt = 0;
  };

  ws.onmessage = (ev) => {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (!msg || !msg.type) return;

    if (msg.eventTimeMs) {
      _feedMeta.lastEventTsMs = msg.eventTimeMs;
      _feedMeta.lastLatencyMs = Math.max(0, Date.now() - msg.eventTimeMs);
    }

    if (msg.type === 'status') {
      _updateMetaFromPayload(msg);
      _emit({ type: 'status', meta: getFeedMeta() });
      return;
    }

    if (msg.type === 'ticker' && msg.data) {
      const p = msg.data;
      _pairsMap.set(p.symbol, p);
      const idx = _pairsList.findIndex((x) => x.symbol === p.symbol);
      if (idx >= 0) _pairsList[idx] = p;
      _emit({ type: 'ticker', pair: p, meta: getFeedMeta() });
      return;
    }

    if (msg.type === 'depth' && msg.symbol === _activeSymbol && msg.orderbook) {
      _currentBook = msg.orderbook;
      _emit({ type: 'depth', symbol: msg.symbol });
      return;
    }

    if (msg.type === 'trade' && msg.symbol === _activeSymbol && msg.trade) {
      _currentTrades.unshift(msg.trade);
      if (_currentTrades.length > 30) _currentTrades.length = 30;
      _emit({ type: 'trade', symbol: msg.symbol, trade: msg.trade });
      return;
    }

    if (msg.type === 'kline' && msg.symbol === _activeSymbol && msg.candle) {
      _emit({ type: 'kline', symbol: msg.symbol, candle: msg.candle });
    }
  };

  ws.onclose = () => {
    if (_ws === ws) _ws = null;
    if (_listeners.size === 0) return;
    _feedMeta.status = 'reconnecting';
    _emit({ type: 'status', meta: getFeedMeta() });
    const delay = Math.min(15000, 1000 * (2 ** Math.min(_wsAttempt, 4))) + Math.random() * 500;
    _wsAttempt += 1;
    _wsReconnectTimer = setTimeout(_connectWs, delay);
  };

  ws.onerror = () => {
    // onclose handles reconnect
  };
}

export function setActiveStream(symbol, timeframe) {
  _activeSymbol = symbol;
  _activeTimeframe = timeframe;
  if (_ws && _ws.readyState === WebSocket.OPEN) {
    _ws.send(JSON.stringify({ action: 'subscribe', symbol, timeframe }));
  } else {
    _connectWs();
  }
}

export function subscribe(symbol, timeframe, callback) {
  _activeSymbol = symbol;
  _activeTimeframe = timeframe;
  _listeners.add(callback);
  _connectWs();
  return () => {
    _listeners.delete(callback);
    if (_listeners.size === 0 && _ws) {
      _ws.close();
      _ws = null;
    }
  };
}
