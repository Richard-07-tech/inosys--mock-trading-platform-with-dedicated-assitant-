/**
 * terminal-chart.js — TradingView Lightweight Charts v5.3.0 wrapper for VAULT.
 * Uses local bundle /static/js/vendor/lightweight-charts.standalone.production.js
 * (Apache-2.0 License, Copyright TradingView, Inc.)
 */

function calcSMA(candles, period) {
  const out = [];
  let sum = 0;
  for (let i = 0; i < candles.length; i++) {
    sum += candles[i].close;
    if (i >= period) sum -= candles[i - period].close;
    if (i >= period - 1) {
      out.push({ time: candles[i].time, value: Number((sum / period).toPrecision(8)) });
    }
  }
  return out;
}

function calcEMA(candles, period) {
  const out = [];
  if (!candles.length) return out;
  const k = 2 / (period + 1);
  let ema = candles[0].close;
  for (let i = 0; i < candles.length; i++) {
    ema = candles[i].close * k + ema * (1 - k);
    if (i >= period - 1) {
      out.push({ time: candles[i].time, value: Number(ema.toPrecision(8)) });
    }
  }
  return out;
}

function calcRSI(candles, period = 14) {
  const out = [];
  if (candles.length <= period) return out;
  let gains = 0;
  let losses = 0;
  for (let i = 1; i <= period; i++) {
    const diff = candles[i].close - candles[i - 1].close;
    if (diff >= 0) gains += diff;
    else losses -= diff;
  }
  let avgGain = gains / period;
  let avgLoss = losses / period;
  for (let i = period; i < candles.length; i++) {
    if (i > period) {
      const diff = candles[i].close - candles[i - 1].close;
      avgGain = (avgGain * (period - 1) + Math.max(0, diff)) / period;
      avgLoss = (avgLoss * (period - 1) + Math.max(0, -diff)) / period;
    }
    const rs = avgLoss === 0 ? 100 : avgGain / avgLoss;
    const rsi = 100 - 100 / (1 + rs);
    out.push({ time: candles[i].time, value: Number(rsi.toFixed(2)) });
  }
  return out;
}

export class TerminalChart {
  constructor(container, { onCrosshair } = {}) {
    this.container = container;
    this.onCrosshair = onCrosshair;
    this.chart = null;
    this.mainSeries = null;
    this.volSeries = null;
    this.ma7Series = null;
    this.ma25Series = null;
    this.ma99Series = null;
    this.emaSeries = null;
    this.rsiSeries = null;
    this.highLine = null;
    this.lowLine = null;
    this.chartType = 'candlestick'; // 'candlestick' | 'line'
    this.indicators = { ma: true, ema: false, rsi: false, volume: true };
    this.logScale = false;
    this.autoScale = true;
    this._candles = [];
    this._high24h = null;
    this._low24h = null;
    this._ro = null;
    this._init();
  }

  _init() {
    const LWC = window.LightweightCharts;
    if (!LWC) {
      this.container.innerHTML = '<div style="padding:24px;color:var(--text-muted);font-size:12px;">Chart library unavailable.</div>';
      return;
    }
    this.chart = LWC.createChart(this.container, {
      layout: {
        background: { color: '#101012' },
        textColor: '#a1a1aa',
        fontFamily: "'JetBrains Mono', ui-monospace, monospace",
        fontSize: 11,
      },
      grid: {
        vertLines: { color: 'rgba(35, 35, 40, 0.65)' },
        horzLines: { color: 'rgba(35, 35, 40, 0.65)' },
      },
      crosshair: {
        mode: 0,
        vertLine: { color: 'rgba(212, 162, 89, 0.40)', width: 1, style: 2, labelBackgroundColor: '#1a1a1f' },
        horzLine: { color: 'rgba(212, 162, 89, 0.40)', width: 1, style: 2, labelBackgroundColor: '#1a1a1f' },
      },
      rightPriceScale: {
        borderColor: '#232328',
        autoScale: this.autoScale,
      },
      timeScale: {
        borderColor: '#232328',
        timeVisible: true,
        secondsVisible: false,
      },
      handleScroll: true,
      handleScale: true,
    });

    this.chart.subscribeCrosshairMove((param) => {
      if (!this.onCrosshair) return;
      if (!param.time || !this.mainSeries) {
        const last = this._candles[this._candles.length - 1];
        if (last) this.onCrosshair(this._buildReadout(last));
        return;
      }
      const bar = param.seriesData.get(this.mainSeries);
      if (bar) {
        const candle = this._candles.find(c => c.time === param.time) || bar;
        this.onCrosshair(this._buildReadout(candle));
      }
    });

    this._ro = new ResizeObserver(() => {
      if (!this.chart || !this.container) return;
      const w = this.container.clientWidth;
      const h = this.container.clientHeight;
      if (w > 0 && h > 0) this.chart.resize(w, h);
    });
    this._ro.observe(this.container);
  }

  _buildReadout(c) {
    const o = c.open ?? c.value;
    const h = c.high ?? c.value;
    const l = c.low ?? c.value;
    const cl = c.close ?? c.value;
    const chg = o ? ((cl - o) / o) * 100 : 0;
    const ma7 = calcSMA(this._candles, 7).slice(-1)[0]?.value ?? null;
    const ma25 = calcSMA(this._candles, 25).slice(-1)[0]?.value ?? null;
    const ma99 = calcSMA(this._candles, 99).slice(-1)[0]?.value ?? null;
    return { open: o, high: h, low: l, close: cl, volume: c.volume ?? 0, chgPct: chg, ma7, ma25, ma99 };
  }

  _clearSeries() {
    if (!this.chart) return;
    for (const key of ['mainSeries', 'volSeries', 'ma7Series', 'ma25Series', 'ma99Series', 'emaSeries', 'rsiSeries']) {
      if (this[key]) {
        try { this.chart.removeSeries(this[key]); } catch { /* ignore */ }
        this[key] = null;
      }
    }
    this.highLine = null;
    this.lowLine = null;
  }

  setData(candles, { high24h, low24h } = {}) {
    this._candles = candles || [];
    if (high24h != null) this._high24h = high24h;
    if (low24h != null) this._low24h = low24h;
    if (!this.chart || !window.LightweightCharts) return;
    const LWC = window.LightweightCharts;

    this._clearSeries();

    if (this.chartType === 'candlestick') {
      this.mainSeries = this.chart.addSeries(LWC.CandlestickSeries, {
        upColor: '#10b981',
        downColor: '#ef4444',
        borderUpColor: '#10b981',
        borderDownColor: '#ef4444',
        wickUpColor: '#10b981',
        wickDownColor: '#ef4444',
      });
      this.mainSeries.setData(this._candles);
    } else {
      this.mainSeries = this.chart.addSeries(LWC.LineSeries, {
        color: '#d4a259',
        lineWidth: 2,
      });
      this.mainSeries.setData(this._candles.map(c => ({ time: c.time, value: c.close })));
    }

    // 24h High / Low price lines
    if (this._high24h != null) {
      this.highLine = this.mainSeries.createPriceLine({
        price: this._high24h,
        color: '#10b981',
        lineWidth: 1,
        lineStyle: 2,
        axisLabelVisible: true,
        title: '24h High',
      });
    }
    if (this._low24h != null) {
      this.lowLine = this.mainSeries.createPriceLine({
        price: this._low24h,
        color: '#ef4444',
        lineWidth: 1,
        lineStyle: 2,
        axisLabelVisible: true,
        title: '24h Low',
      });
    }

    if (this.indicators.volume) {
      this.volSeries = this.chart.addSeries(LWC.HistogramSeries, {
        priceFormat: { type: 'volume' },
        priceScaleId: 'vol',
      });
      this.chart.priceScale('vol').applyOptions({
        scaleMargins: { top: 0.8, bottom: 0 },
      });
      this.volSeries.setData(this._candles.map(c => ({
        time: c.time,
        value: c.volume,
        color: c.close >= c.open ? 'rgba(16, 185, 129, 0.28)' : 'rgba(239, 68, 68, 0.28)',
      })));
    }

    if (this.indicators.ma) {
      this.ma7Series = this.chart.addSeries(LWC.LineSeries, { color: '#d4a259', lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
      this.ma25Series = this.chart.addSeries(LWC.LineSeries, { color: '#f472b6', lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
      this.ma99Series = this.chart.addSeries(LWC.LineSeries, { color: '#38bdf8', lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
      this.ma7Series.setData(calcSMA(this._candles, 7));
      this.ma25Series.setData(calcSMA(this._candles, 25));
      this.ma99Series.setData(calcSMA(this._candles, 99));
    }

    if (this.indicators.ema) {
      this.emaSeries = this.chart.addSeries(LWC.LineSeries, { color: '#fb923c', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false });
      this.emaSeries.setData(calcEMA(this._candles, 20));
    }

    if (this.indicators.rsi) {
      // Sub-pane 1 in Lightweight Charts v5
      this.rsiSeries = this.chart.addSeries(LWC.LineSeries, {
        color: '#d4a259',
        lineWidth: 1.5,
        priceLineVisible: false,
      }, 1);
      this.rsiSeries.setData(calcRSI(this._candles, 14));
    }

    this.applyScale();
    this.chart.timeScale().fitContent();
    const last = this._candles[this._candles.length - 1];
    if (last && this.onCrosshair) this.onCrosshair(this._buildReadout(last));
  }

  updateLastCandle(candle) {
    if (!this.mainSeries || !candle) return;
    if (this._candles.length && this._candles[this._candles.length - 1].time === candle.time) {
      this._candles[this._candles.length - 1] = candle;
    } else {
      this._candles.push(candle);
    }
    if (this.chartType === 'candlestick') {
      this.mainSeries.update(candle);
    } else {
      this.mainSeries.update({ time: candle.time, value: candle.close });
    }
    if (this.volSeries) {
      this.volSeries.update({
        time: candle.time,
        value: candle.volume,
        color: candle.close >= candle.open ? 'rgba(16, 185, 129, 0.28)' : 'rgba(239, 68, 68, 0.28)',
      });
    }
    if (this.indicators.ma) {
      if (this.ma7Series && this._candles.length >= 7) {
        const last7 = calcSMA(this._candles.slice(-7), 7);
        if (last7.length) this.ma7Series.update(last7[last7.length - 1]);
      }
      if (this.ma25Series && this._candles.length >= 25) {
        const last25 = calcSMA(this._candles.slice(-25), 25);
        if (last25.length) this.ma25Series.update(last25[last25.length - 1]);
      }
      if (this.ma99Series && this._candles.length >= 99) {
        const last99 = calcSMA(this._candles.slice(-99), 99);
        if (last99.length) this.ma99Series.update(last99[last99.length - 1]);
      }
    }
    if (this.indicators.ema && this.emaSeries && this._candles.length >= 20) {
      const emaPts = calcEMA(this._candles, 20);
      if (emaPts.length) this.emaSeries.update(emaPts[emaPts.length - 1]);
    }
    if (this.indicators.rsi && this.rsiSeries && this._candles.length > 14) {
      const rsiPts = calcRSI(this._candles.slice(-40), 14);
      if (rsiPts.length) this.rsiSeries.update(rsiPts[rsiPts.length - 1]);
    }
    if (this.onCrosshair) this.onCrosshair(this._buildReadout(candle));
  }

  setChartType(type) {
    if (this.chartType === type) return;
    this.chartType = type;
    this.setData(this._candles, { high24h: this._high24h, low24h: this._low24h });
  }

  setIndicator(name, enabled) {
    this.indicators[name] = enabled;
    this.setData(this._candles, { high24h: this._high24h, low24h: this._low24h });
  }

  applyScale() {
    if (!this.chart || !window.LightweightCharts) return;
    const LWC = window.LightweightCharts;
    this.chart.priceScale('right').applyOptions({
      mode: this.logScale ? LWC.PriceScaleMode.Logarithmic : LWC.PriceScaleMode.Normal,
      autoScale: this.autoScale,
    });
  }

  destroy() {
    this._ro?.disconnect();
    this.chart?.remove();
    this.chart = null;
  }
}
