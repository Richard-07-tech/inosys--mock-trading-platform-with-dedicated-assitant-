/**
 * terminal-ui.js — VAULT Trading Terminal controller.
 * Wires market-data.js + terminal-chart.js + Spot Order Simulation + Ticker + Assistant Dock.
 */

import {
  formatPrice,
  formatQty,
  getCandles,
  getFeedMeta,
  getOrderBook,
  getPair,
  getPairs,
  getTrades,
  loadPairs,
  loadSnapshot,
  setActiveStream,
  subscribe,
} from './market-data.js';
import { TerminalChart } from './terminal-chart.js';

const DEMO_BALANCES = {
  INR: 2500000,   // ₹25,00,000 demo INR
  USDT: 25000,    // 25,000 demo USDT
  BTC: 0.45,
  ETH: 6.5,
  SOL: 120,
  XRP: 8500,
  DOGE: 45000,
  SHIB: 25000000,
  USDC: 15000,
  BNB: 18,
  ADA: 12000,
  TRX: 25000,
  AVAX: 160,
  LINK: 320,
  DOT: 900,
  LTC: 45,
  NEAR: 1100,
  BCH: 12,
  XLM: 18000,
  ATOM: 750,
  UNI: 850,
  AAVE: 32,
};

export function initTerminal({ onAskAssistant, onShowToast } = {}) {
  let currentSymbol = 'BTC/INR';
  let currentTF = '1h';
  let quoteFilter = 'INR';
  let pairSearch = '';
  let pairSort = { key: 'symbol', dir: 1 };
  let bookView = 'both'; // 'both' | 'bids' | 'asks'
  let bookGrouping = 1;
  let orderSide = 'buy';
  let orderType = 'limit';
  let openOrders = [];
  let unsub = null;
  let rafPending = false;
  let dirty = { ticker: false, depth: false, trade: false, status: false, candle: null };
  let lastRenderedPrice = null;
  let switchSeq = 0;

  const favs = new Set(JSON.parse(localStorage.getItem('vault_fav_pairs') || '["BTC/INR","ETH/INR","BTC/USDT"]'));

  // ── Chart ──────────────────────────────────────────────────────────────────
  const chartContainer = document.getElementById('tv-chart-container');
  const chart = new TerminalChart(chartContainer, {
    onCrosshair(ro) {
      const p = getPair(currentSymbol);
      document.getElementById('ro-open').textContent = formatPrice(ro.open, p.quote, p.tick);
      document.getElementById('ro-high').textContent = formatPrice(ro.high, p.quote, p.tick);
      document.getElementById('ro-low').textContent = formatPrice(ro.low, p.quote, p.tick);
      document.getElementById('ro-close').textContent = formatPrice(ro.close, p.quote, p.tick);
      const chgEl = document.getElementById('ro-chg');
      chgEl.textContent = `${ro.chgPct >= 0 ? '+' : ''}${ro.chgPct.toFixed(2)}%`;
      chgEl.className = ro.chgPct >= 0 ? 'price-up font-tabular' : 'price-down font-tabular';
      document.getElementById('leg-ma7').textContent = ro.ma7 ? formatPrice(ro.ma7, p.quote, p.tick) : '—';
      document.getElementById('leg-ma25').textContent = ro.ma25 ? formatPrice(ro.ma25, p.quote, p.tick) : '—';
      document.getElementById('leg-ma99').textContent = ro.ma99 ? formatPrice(ro.ma99, p.quote, p.tick) : '—';
    },
  });

  function getTerminalContext() {
    const activeInds = Object.entries(chart.indicators)
      .filter(([, v]) => v)
      .map(([k]) => k.toUpperCase());
    const p = getPair(currentSymbol);
    const meta = getFeedMeta();
    return {
      pair: currentSymbol,
      timeframe: currentTF,
      indicators: activeInds,
      data_mode: meta.mode === 'simulated' ? 'simulated' : 'live',
      last_price: p.lastPrice || null,
      change_pct: p.changePct ?? null,
    };
  }

  function renderFeedStatus() {
    const meta = getFeedMeta();
    const badge = document.getElementById('feed-status-badge');
    if (badge) {
      badge.className = 'feed-badge';
      if (meta.mode === 'simulated' || meta.status === 'simulated') {
        badge.classList.add('is-simulated');
        badge.textContent = 'Simulated (feed unavailable)';
      } else if (meta.status === 'connected') {
        badge.classList.add('is-connected');
        badge.textContent = 'Live · Binance';
      } else if (meta.status === 'stale') {
        badge.classList.add('is-stale');
        badge.textContent = 'Live · Stale';
      } else {
        badge.classList.add('is-reconnecting');
        badge.textContent = 'Reconnecting…';
      }
    }
    const fxPill = document.getElementById('fx-converted-pill');
    if (fxPill) {
      if (currentSymbol.endsWith('/INR')) {
        fxPill.style.display = 'inline-flex';
        fxPill.textContent = `≈ INR · ${meta.fxRate.toFixed(2)} (${meta.fxSource})`;
        fxPill.title = `INR prices converted from live USDT via ${meta.fxSource} (approximate)`;
      } else {
        fxPill.style.display = 'none';
      }
    }
  }

  // ── Header & Pair Switch ───────────────────────────────────────────────────
  function renderPairHeader(pair, direction = 'flat') {
    document.getElementById('hdr-pair-symbol').textContent = pair.symbol;
    document.getElementById('hdr-pair-base').textContent = `${pair.base} / ${pair.quote}`;
    const lp = document.getElementById('hdr-last-price');
    lp.textContent = formatPrice(pair.lastPrice, pair.quote, pair.tick);
    lp.classList.toggle('down', direction === 'down' || pair.changePct < 0);
    if (lastRenderedPrice != null && pair.lastPrice && pair.lastPrice !== lastRenderedPrice) {
      const cls = pair.lastPrice > lastRenderedPrice ? 'price-flash-up' : 'price-flash-down';
      lp.classList.remove('price-flash-up', 'price-flash-down');
      void lp.offsetWidth;
      lp.classList.add(cls);
    }
    lastRenderedPrice = pair.lastPrice;
    renderFeedStatus();

    const chg = document.getElementById('hdr-24h-chg');
    chg.textContent = `${pair.changePct >= 0 ? '+' : ''}${pair.changePct.toFixed(2)}%`;
    chg.className = 'pair-stat-val font-tabular ' + (pair.changePct >= 0 ? 'price-up' : 'price-down');

    document.getElementById('hdr-24h-high').textContent = formatPrice(pair.high24h, pair.quote, pair.tick);
    document.getElementById('hdr-24h-low').textContent = formatPrice(pair.low24h, pair.quote, pair.tick);
    document.getElementById('hdr-24h-vol-base').textContent = `${formatQty(pair.volBase, pair.step)} ${pair.base}`;
    document.getElementById('hdr-24h-vol-quote').textContent = formatPrice(pair.volQuote, pair.quote, pair.tick);
  }

  // ── Pairs List ─────────────────────────────────────────────────────────────
  function renderPairsList() {
    const listEl = document.getElementById('pairs-list');
    let pairs = getPairs();
    if (quoteFilter === 'FAV') {
      pairs = pairs.filter(p => favs.has(p.symbol));
    } else {
      pairs = pairs.filter(p => p.quote === quoteFilter);
    }
    if (pairSearch) {
      const q = pairSearch.toLowerCase();
      pairs = pairs.filter(p => p.symbol.toLowerCase().includes(q));
    }
    pairs.sort((a, b) => {
      const av = pairSort.key === 'price' ? a.lastPrice : pairSort.key === 'change' ? a.changePct : a.symbol;
      const bv = pairSort.key === 'price' ? b.lastPrice : pairSort.key === 'change' ? b.changePct : b.symbol;
      if (av < bv) return -1 * pairSort.dir;
      if (av > bv) return 1 * pairSort.dir;
      return 0;
    });

    listEl.innerHTML = '';
    for (const p of pairs) {
      const row = document.createElement('div');
      row.className = 'pair-row' + (p.symbol === currentSymbol ? ' active' : '');
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', String(p.symbol === currentSymbol));
      row.dataset.symbol = p.symbol;

      const star = document.createElement('button');
      star.type = 'button';
      star.className = 'star-btn' + (favs.has(p.symbol) ? ' fav' : '');
      star.textContent = favs.has(p.symbol) ? '★' : '☆';
      star.setAttribute('aria-label', `Favorite ${p.symbol}`);
      star.addEventListener('click', (e) => {
        e.stopPropagation();
        if (favs.has(p.symbol)) favs.delete(p.symbol);
        else favs.add(p.symbol);
        localStorage.setItem('vault_fav_pairs', JSON.stringify([...favs]));
        renderPairsList();
      });

      const sym = document.createElement('span');
      sym.textContent = p.symbol;

      const pr = document.createElement('span');
      pr.className = 'font-tabular';
      pr.textContent = formatPrice(p.lastPrice, p.quote, p.tick);

      const ch = document.createElement('span');
      ch.className = 'font-tabular ' + (p.changePct >= 0 ? 'price-up' : 'price-down');
      ch.textContent = `${p.changePct >= 0 ? '+' : ''}${p.changePct.toFixed(2)}%`;

      row.append(star, sym, pr, ch);
      row.addEventListener('click', () => switchPair(p.symbol));
      listEl.appendChild(row);
    }
  }

  // ── Order Book ─────────────────────────────────────────────────────────────
  function renderOrderBook() {
    const p = getPair(currentSymbol);
    const depth = bookView === 'both' ? 9 : 16;
    const book = getOrderBook(currentSymbol, bookGrouping, depth);

    const asksEl = document.getElementById('book-asks');
    const bidsEl = document.getElementById('book-bids');
    asksEl.innerHTML = '';
    bidsEl.innerHTML = '';

    document.getElementById('book-hdr-price').textContent = `Price (${p.quote})`;
    document.getElementById('book-hdr-amt').textContent = `Amt (${p.base})`;

    if (bookView !== 'bids') {
      for (const a of book.asks) {
        const r = createBookRow(a, 'ask', p);
        asksEl.appendChild(r);
      }
    }
    if (bookView !== 'asks') {
      for (const b of book.bids) {
        const r = createBookRow(b, 'bid', p);
        bidsEl.appendChild(r);
      }
    }

    document.getElementById('book-mid-price').textContent = formatPrice(book.midPrice, p.quote, p.tick);
    document.getElementById('book-spread').textContent = `Spread ${formatPrice(book.spread, p.quote, p.tick)}`;
  }

  function formatCompactTotal(val, quote) {
    if (val == null || Number.isNaN(val)) return '—';
    const n = Number(val);
    const prefix = quote === 'INR' ? '₹' : '';
    if (quote === 'INR') {
      if (n >= 1e7) return `${prefix}${(n / 1e7).toFixed(2)}Cr`;
      if (n >= 1e5) return `${prefix}${(n / 1e5).toFixed(2)}L`;
      if (n >= 1e3) return `${prefix}${(n / 1e3).toFixed(1)}K`;
      return `${prefix}${n.toFixed(0)}`;
    }
    if (n >= 1e6) return `${(n / 1e6).toFixed(2)}M`;
    if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
    return n.toFixed(2);
  }

  function createBookRow(entry, side, pair) {
    const row = document.createElement('div');
    row.className = `book-row book-row--${side} font-tabular`;
    const bar = document.createElement('div');
    bar.className = 'book-depth-bar';
    bar.style.width = `${entry.depthPct.toFixed(1)}%`;

    const sPrice = document.createElement('span');
    sPrice.className = side === 'ask' ? 'price-down' : 'price-up';
    sPrice.textContent = formatPrice(entry.price, pair.quote, pair.tick);

    const sQty = document.createElement('span');
    sQty.textContent = formatQty(entry.qty, pair.step);

    const sTot = document.createElement('span');
    sTot.textContent = formatCompactTotal(entry.total, pair.quote);
    sTot.title = formatPrice(entry.total, pair.quote, pair.tick);

    row.append(bar, sPrice, sQty, sTot);
    row.addEventListener('click', () => {
      if (orderType !== 'market') {
        document.getElementById('ord-price').value = entry.price;
        recalcOrder();
      }
    });
    return row;
  }

  // ── Market Trades ──────────────────────────────────────────────────────────
  function renderTrades() {
    const p = getPair(currentSymbol);
    const trades = getTrades(currentSymbol);
    const el = document.getElementById('trades-list');
    el.innerHTML = '';
    for (const t of trades) {
      const row = document.createElement('div');
      row.className = 'trade-row font-tabular';
      const sP = document.createElement('span');
      sP.className = t.side === 'buy' ? 'price-up' : 'price-down';
      sP.textContent = formatPrice(t.price, p.quote, p.tick);
      const sQ = document.createElement('span');
      sQ.textContent = formatQty(t.qty, p.step);
      const sT = document.createElement('span');
      sT.style.color = 'var(--text-muted)';
      const dt = t.time instanceof Date ? t.time : new Date(Number(t.time) || Date.now());
      sT.textContent = dt.toTimeString().slice(0, 8);
      row.append(sP, sQ, sT);
      el.appendChild(row);
    }
  }

  // ── Bottom Ticker ──────────────────────────────────────────────────────────
  function renderTicker() {
    const track = document.getElementById('ticker-track');
    const pairs = getPairs();
    track.innerHTML = '';
    const buildChunk = () => {
      const frag = document.createDocumentFragment();
      for (const p of pairs) {
        const item = document.createElement('span');
        item.className = 'ticker-item font-tabular';
        item.innerHTML = '';
        const sym = document.createElement('span');
        sym.style.color = 'var(--text-secondary)';
        sym.textContent = p.symbol;
        const pr = document.createElement('span');
        pr.textContent = formatPrice(p.lastPrice, p.quote, p.tick);
        const ch = document.createElement('span');
        ch.className = p.changePct >= 0 ? 'price-up' : 'price-down';
        ch.textContent = `${p.changePct >= 0 ? '+' : ''}${p.changePct.toFixed(2)}%`;
        item.append(sym, pr, ch);
        item.addEventListener('click', () => switchPair(p.symbol));
        frag.appendChild(item);
      }
      return frag;
    };
    // Duplicate once for seamless CSS marquee loop
    track.append(buildChunk(), buildChunk());
  }

  // ── Order Panel (Simulation Only) ──────────────────────────────────────────
  function updateOrderUnits() {
    const p = getPair(currentSymbol);
    document.getElementById('ord-price-unit').textContent = p.quote;
    document.getElementById('ord-stop-unit').textContent = p.quote;
    document.getElementById('ord-amt-unit').textContent = p.base;
    document.getElementById('ord-tot-unit').textContent = p.quote;
    const bal = orderSide === 'buy' ? (DEMO_BALANCES[p.quote] ?? 0) : (DEMO_BALANCES[p.base] ?? 0);
    const balUnit = orderSide === 'buy' ? p.quote : p.base;
    document.getElementById('ord-avail-bal').textContent =
      orderSide === 'buy'
        ? `${formatPrice(bal, p.quote, p.tick)} ${balUnit}`
        : `${formatQty(bal, p.step)} ${balUnit}`;
    const btn = document.getElementById('ord-submit-btn');
    btn.textContent = `${orderSide === 'buy' ? 'BUY' : 'SELL'} ${p.base} (DEMO)`;
    btn.classList.toggle('sell', orderSide === 'sell');
    recalcOrder();
  }

  function recalcOrder() {
    const p = getPair(currentSymbol);
    const priceInput = document.getElementById('ord-price');
    const amtInput = document.getElementById('ord-amount');
    const totInput = document.getElementById('ord-total');
    const price = orderType === 'market' ? p.lastPrice : (parseFloat(priceInput.value) || 0);
    const amt = parseFloat(amtInput.value) || 0;
    const total = price * amt;
    if (document.activeElement !== totInput) {
      totInput.value = total > 0 ? total.toFixed(p.quote === 'INR' ? 2 : 4) : '';
    }
    const fee = amt * 0.003;
    const maxBuy = orderSide === 'buy' && price > 0 ? (DEMO_BALANCES[p.quote] ?? 0) / price : (DEMO_BALANCES[p.base] ?? 0);
    const receive = orderSide === 'buy' ? Math.max(0, amt - fee) : Math.max(0, total * (1 - 0.003));
    document.getElementById('ord-fee').textContent = `${fee.toFixed(5)} ${p.base} (0.3%)`;
    document.getElementById('ord-max').textContent = `${formatQty(maxBuy, p.step)} ${p.base}`;
    document.getElementById('ord-receive').textContent =
      orderSide === 'buy' ? `${formatQty(receive, p.step)} ${p.base}` : `${formatPrice(receive, p.quote, p.tick)} ${p.quote}`;
  }

  function validateOrder() {
    const p = getPair(currentSymbol);
    const errEl = document.getElementById('ord-error');
    const price = orderType === 'market' ? p.lastPrice : parseFloat(document.getElementById('ord-price').value);
    const stopP = parseFloat(document.getElementById('ord-stop').value);
    const amt = parseFloat(document.getElementById('ord-amount').value);

    if (orderType !== 'market' && (!Number.isFinite(price) || price <= 0)) {
      errEl.textContent = 'Enter a positive limit price.';
      return null;
    }
    if (orderType === 'stop_limit' && (!Number.isFinite(stopP) || stopP <= 0)) {
      errEl.textContent = 'Enter a positive stop trigger price.';
      return null;
    }
    if (!Number.isFinite(amt) || amt <= 0) {
      errEl.textContent = 'Enter a positive order amount.';
      return null;
    }
    const total = price * amt;
    if (orderSide === 'buy' && total > (DEMO_BALANCES[p.quote] ?? 0)) {
      errEl.textContent = `Exceeds demo ${p.quote} balance.`;
      return null;
    }
    if (orderSide === 'sell' && amt > (DEMO_BALANCES[p.base] ?? 0)) {
      errEl.textContent = `Exceeds demo ${p.base} balance.`;
      return null;
    }
    errEl.textContent = '';
    return { pair: p.symbol, side: orderSide, type: orderType, price, amt, total, quote: p.quote, base: p.base, tick: p.tick, step: p.step };
  }

  function renderOpenOrders() {
    const box = document.getElementById('open-orders-list');
    document.getElementById('open-orders-count').textContent = String(openOrders.length);
    if (!openOrders.length) {
      box.innerHTML = '<div style="color:var(--text-muted);padding:4px 0;">No simulated open orders.</div>';
      return;
    }
    box.innerHTML = '';
    for (const o of openOrders) {
      const row = document.createElement('div');
      row.className = 'open-order-item font-tabular';
      row.innerHTML = '';
      const left = document.createElement('span');
      left.className = o.side === 'buy' ? 'price-up' : 'price-down';
      left.textContent = `${o.side.toUpperCase()} ${o.pair}`;
      const right = document.createElement('span');
      right.textContent = `${formatQty(o.amt, o.step)} @ ${formatPrice(o.price, o.quote, o.tick)}`;
      row.append(left, right);
      box.appendChild(row);
    }
  }

  // ── Switch Pair ────────────────────────────────────────────────────────────
  function showSkeletons() {
    const skel = '<div class="skeleton-line"></div><div class="skeleton-line"></div><div class="skeleton-line"></div>';
    const asksEl = document.getElementById('book-asks');
    const bidsEl = document.getElementById('book-bids');
    const tradesEl = document.getElementById('trades-list');
    if (asksEl) asksEl.innerHTML = skel;
    if (bidsEl) bidsEl.innerHTML = skel;
    if (tradesEl) tradesEl.innerHTML = skel;
  }

  function flushRafUpdates() {
    rafPending = false;
    if (dirty.status) {
      dirty.status = false;
      renderFeedStatus();
    }
    if (dirty.ticker) {
      dirty.ticker = false;
      const p = getPair(currentSymbol);
      renderPairHeader(p);
      renderPairsList();
      renderTicker();
    }
    if (dirty.depth) {
      dirty.depth = false;
      renderOrderBook();
    }
    if (dirty.trade) {
      dirty.trade = false;
      renderTrades();
    }
    if (dirty.candle) {
      const c = dirty.candle;
      dirty.candle = null;
      chart.updateLastCandle(c);
    }
  }

  function ensureSubscribed() {
    if (unsub) {
      setActiveStream(currentSymbol, currentTF);
      return;
    }
    unsub = subscribe(currentSymbol, currentTF, (ev) => {
      if (ev.type === 'status') dirty.status = true;
      else if (ev.type === 'ticker') dirty.ticker = true;
      else if (ev.type === 'depth') dirty.depth = true;
      else if (ev.type === 'trade') dirty.trade = true;
      else if (ev.type === 'kline' && ev.candle) dirty.candle = ev.candle;

      if (!rafPending) {
        rafPending = true;
        requestAnimationFrame(flushRafUpdates);
      }
    });
  }

  async function switchPair(symbol) {
    const seq = ++switchSeq;
    currentSymbol = symbol;
    lastRenderedPrice = null;
    const pInit = getPair(symbol);
    document.getElementById('ord-price').value = pInit.lastPrice || '';
    document.getElementById('ord-amount').value = '';
    document.getElementById('ord-total').value = '';
    document.getElementById('ord-error').textContent = '';

    renderPairHeader(pInit);
    renderPairsList();
    updateOrderUnits();
    showSkeletons();
    ensureSubscribed();

    try {
      const [snap, candles] = await Promise.all([
        loadSnapshot(symbol, currentTF),
        getCandles(symbol, currentTF),
      ]);
      if (seq !== switchSeq) return;
      const p = snap?.pair || getPair(symbol);
      if (!document.getElementById('ord-price').value && p.lastPrice) {
        document.getElementById('ord-price').value = p.lastPrice;
      }
      renderPairHeader(p);
      renderPairsList();
      chart.setData(candles, { high24h: p.high24h, low24h: p.low24h });
      renderOrderBook();
      renderTrades();
      renderTicker();
      updateOrderUnits();
    } catch {
      if (seq === switchSeq) {
        renderFeedStatus();
        onShowToast?.('Market feed temporarily unavailable — retrying', 'warning');
      }
    }
  }

  // ── Bind UI Controls ───────────────────────────────────────────────────────
  document.getElementById('pairs-search').addEventListener('input', (e) => {
    pairSearch = e.target.value.trim();
    renderPairsList();
  });
  document.querySelectorAll('.quote-tab').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.quote-tab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      quoteFilter = btn.dataset.quote;
      renderPairsList();
    });
  });
  document.querySelectorAll('.pairs-sort-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const k = btn.dataset.sort;
      if (pairSort.key === k) pairSort.dir *= -1;
      else pairSort = { key: k, dir: 1 };
      renderPairsList();
    });
  });

  document.querySelectorAll('.book-view-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.book-view-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      bookView = btn.dataset.view;
      renderOrderBook();
    });
  });
  document.getElementById('book-grouping').addEventListener('change', (e) => {
    bookGrouping = parseFloat(e.target.value) || 1;
    renderOrderBook();
  });

  document.querySelectorAll('.tf-btn').forEach(btn => {
    btn.addEventListener('click', async () => {
      document.querySelectorAll('.tf-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentTF = btn.dataset.tf;
      const seq = ++switchSeq;
      setActiveStream(currentSymbol, currentTF);
      try {
        const candles = await getCandles(currentSymbol, currentTF);
        if (seq !== switchSeq) return;
        const p = getPair(currentSymbol);
        chart.setData(candles, { high24h: p.high24h, low24h: p.low24h });
      } catch {
        if (seq === switchSeq) {
          onShowToast?.('Failed to load candles for timeframe', 'warning');
        }
      }
    });
  });

  document.querySelectorAll('[data-ctype]').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-ctype]').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      chart.setChartType(btn.dataset.ctype);
    });
  });

  const indBtn = document.getElementById('ind-menu-btn');
  const indMenu = document.getElementById('ind-menu');
  indBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    indMenu.classList.toggle('open');
  });
  document.addEventListener('click', () => indMenu.classList.remove('open'));
  indMenu.addEventListener('click', (e) => e.stopPropagation());
  indMenu.querySelectorAll('input[type="checkbox"]').forEach(cb => {
    cb.addEventListener('change', () => {
      chart.setIndicator(cb.dataset.ind, cb.checked);
    });
  });

  document.getElementById('btn-log-scale').addEventListener('click', (e) => {
    chart.logScale = !chart.logScale;
    e.currentTarget.classList.toggle('active', chart.logScale);
    chart.applyScale();
  });
  document.getElementById('btn-auto-scale').addEventListener('click', (e) => {
    chart.autoScale = !chart.autoScale;
    e.currentTarget.classList.toggle('active', chart.autoScale);
    chart.applyScale();
  });
  document.getElementById('btn-fullscreen').addEventListener('click', () => {
    const panel = document.getElementById('chart-panel');
    if (!document.fullscreenElement) panel.requestFullscreen?.().catch(() => {});
    else document.exitFullscreen?.().catch(() => {});
  });

  // Order panel bindings
  document.querySelectorAll('.side-tab').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.side-tab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      orderSide = btn.dataset.side;
      updateOrderUnits();
    });
  });
  document.querySelectorAll('.otype-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.otype-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      orderType = btn.dataset.otype;
      document.getElementById('ord-stop-wrap').style.display = orderType === 'stop_limit' ? 'flex' : 'none';
      document.getElementById('ord-price-wrap').style.display = orderType === 'market' ? 'none' : 'flex';
      recalcOrder();
    });
  });
  document.getElementById('ord-price').addEventListener('input', recalcOrder);
  document.getElementById('ord-amount').addEventListener('input', recalcOrder);
  document.getElementById('ord-total').addEventListener('input', () => {
    const p = getPair(currentSymbol);
    const price = orderType === 'market' ? p.lastPrice : (parseFloat(document.getElementById('ord-price').value) || 0);
    const tot = parseFloat(document.getElementById('ord-total').value) || 0;
    if (price > 0) document.getElementById('ord-amount').value = (tot / price).toFixed(5);
    recalcOrder();
  });
  const applyPct = (pct) => {
    const p = getPair(currentSymbol);
    const price = orderType === 'market' ? p.lastPrice : (parseFloat(document.getElementById('ord-price').value) || p.lastPrice);
    if (orderSide === 'buy' && price > 0) {
      const spend = (DEMO_BALANCES[p.quote] ?? 0) * (pct / 100);
      document.getElementById('ord-amount').value = (spend / price).toFixed(5);
    } else if (orderSide === 'sell') {
      const amt = (DEMO_BALANCES[p.base] ?? 0) * (pct / 100);
      document.getElementById('ord-amount').value = amt.toFixed(5);
    }
    document.getElementById('ord-pct-slider').value = String(pct);
    recalcOrder();
  };
  document.getElementById('ord-pct-slider').addEventListener('input', (e) => applyPct(Number(e.target.value)));
  document.querySelectorAll('.pct-ticks button').forEach(b => {
    b.addEventListener('click', () => applyPct(Number(b.dataset.pct)));
  });

  let pendingOrder = null;
  document.getElementById('ord-submit-btn').addEventListener('click', () => {
    const valid = validateOrder();
    if (!valid) return;
    pendingOrder = valid;
    document.getElementById('sim-modal-summary').textContent =
      `${valid.side.toUpperCase()} ${formatQty(valid.amt, valid.step)} ${valid.base} (${valid.type.replace('_', ' ')}) @ ${formatPrice(valid.price, valid.quote, valid.tick)} ${valid.quote} — Total ${formatPrice(valid.total, valid.quote, valid.tick)} ${valid.quote}`;
    document.getElementById('sim-modal').classList.add('open');
  });
  document.getElementById('sim-modal-cancel').addEventListener('click', () => {
    document.getElementById('sim-modal').classList.remove('open');
    pendingOrder = null;
  });
  document.getElementById('sim-modal-confirm').addEventListener('click', () => {
    document.getElementById('sim-modal').classList.remove('open');
    if (pendingOrder) {
      openOrders.unshift(pendingOrder);
      renderOpenOrders();
      onShowToast?.('Simulated order placed — demo only, no real funds', 'success');
      pendingOrder = null;
    }
  });

  // KYC Banner + Quick Chips + Responsive Drawers
  document.getElementById('kyc-close-btn').addEventListener('click', () => {
    document.getElementById('kyc-banner').classList.add('hidden');
  });
  document.getElementById('kyc-verify-btn').addEventListener('click', () => {
    onAskAssistant?.('How do I complete KYC?');
  });
  document.getElementById('pair-drawer-btn').addEventListener('click', () => {
    document.getElementById('term-col-left').classList.toggle('open');
  });
  document.querySelectorAll('.mobile-tab-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.mobile-tab-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const tab = btn.dataset.mtab;
      const left = document.getElementById('term-col-left');
      const center = document.getElementById('term-col-center');
      const right = document.getElementById('term-col-right');
      left.classList.remove('mob-active');
      center.classList.remove('mob-active');
      right.classList.remove('mob-active');
      if (tab === 'chart') center.classList.add('mob-active');
      else if (tab === 'book') left.classList.add('mob-active');
      else right.classList.add('mob-active');
    });
  });

  renderOpenOrders();
  loadPairs()
    .then(() => {
      renderTicker();
      return switchPair('BTC/INR');
    })
    .catch(() => {
      renderFeedStatus();
      onShowToast?.('Unable to load market pairs right now', 'warning');
    });

  return {
    getContext: getTerminalContext,
    switchPair,
    destroy() {
      unsub?.();
      unsub = null;
      chart.destroy();
    },
  };
}
