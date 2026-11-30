/**
 * chart-module.js — TradingView Lightweight Charts wrapper
 * CDN: https://unpkg.com/lightweight-charts/dist/lightweight-charts.standalone.production.js
 *
 * Interface:
 *   ChartModule.init(container, volumeContainer, rsiContainer)
 *   ChartModule.loadPair(pair, timeframe)
 *   ChartModule.destroy()
 */

import { generateOHLCV } from './mock-data.js';

const DARK_THEME = {
  layout:   { background: { color: '#0e1118' }, textColor: '#64748b' },
  grid:     { vertLines: { color: '#1e2535' }, horzLines: { color: '#1e2535' } },
  crosshair: { mode: 1 },
  timeScale: { borderColor: '#1e2535', timeVisible: true, secondsVisible: false },
  rightPriceScale: { borderColor: '#1e2535' },
};

export class ChartModule {
  constructor() {
    this.chart        = null;
    this.volChart     = null;
    this.candleSeries = null;
    this.volSeries    = null;
    this._pair        = 'BTC/USDT';
    this._tf          = '1D';
    this._type        = 'candlestick';
  }

  init(priceEl, volEl) {
    if (!window.LightweightCharts) {
      console.warn('LightweightCharts not loaded');
      return;
    }
    const LC = window.LightweightCharts;

    // ── Main price chart
    this.chart = LC.createChart(priceEl, {
      ...DARK_THEME,
      width:  priceEl.clientWidth,
      height: priceEl.clientHeight || 240,
      handleScale: { axisPressedMouseMove: { price: false } },
    });

    this.candleSeries = this.chart.addCandlestickSeries({
      upColor:   '#22c55e', downColor: '#ef4444',
      borderUpColor: '#22c55e', borderDownColor: '#ef4444',
      wickUpColor:   '#22c55e', wickDownColor:   '#ef4444',
    });

    // ── Volume chart
    this.volChart = LC.createChart(volEl, {
      ...DARK_THEME,
      width:  volEl.clientWidth,
      height: volEl.clientHeight || 80,
      handleScroll: false,
      handleScale:  false,
    });

    this.volSeries = this.volChart.addHistogramSeries({
      color: 'rgba(129,140,248,0.4)',
      priceFormat: { type: 'volume' },
      priceScaleId: 'vol',
    });

    this.volChart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.1, bottom: 0 } });

    // Sync crosshair
    this.chart.timeScale().subscribeVisibleLogicalRangeChange(range => {
      if (range) this.volChart.timeScale().setVisibleLogicalRange(range);
    });

    this._handleResize();
    window.addEventListener('resize', () => this._handleResize());

    this.load();
  }

  _handleResize() {
    const priceEl = this.chart?.chartElement()?.parentElement;
    const volEl   = this.volChart?.chartElement()?.parentElement;
    if (priceEl) this.chart.applyOptions({ width: priceEl.clientWidth, height: priceEl.clientHeight || 240 });
    if (volEl)   this.volChart.applyOptions({ width: volEl.clientWidth, height: volEl.clientHeight || 80 });
  }

  load(pair, tf, type) {
    if (pair)  this._pair = pair;
    if (tf)    this._tf   = tf;
    if (type)  this._type = type;

    if (!this.chart) return;

    const data = generateOHLCV(this._pair, this._tf, 150);

    if (this._type === 'line') {
      // Switch to line: remove candle, add line
      if (this.candleSeries) { this.chart.removeSeries(this.candleSeries); this.candleSeries = null; }
      if (!this.lineSeries) {
        this.lineSeries = this.chart.addLineSeries({ color: '#818cf8', lineWidth: 2, priceLineVisible: false });
      }
      this.lineSeries.setData(data.map(d => ({ time: d.time, value: d.close })));
    } else {
      // Switch to candlestick
      if (this.lineSeries) { this.chart.removeSeries(this.lineSeries); this.lineSeries = null; }
      if (!this.candleSeries) {
        this.candleSeries = this.chart.addCandlestickSeries({
          upColor: '#22c55e', downColor: '#ef4444',
          borderUpColor: '#22c55e', borderDownColor: '#ef4444',
          wickUpColor: '#22c55e', wickDownColor: '#ef4444',
        });
      }
      this.candleSeries.setData(data);
    }

    // Volume colours
    this.volSeries?.setData(data.map(d => ({
      time: d.time,
      value: d.value,
      color: d.close >= d.open ? 'rgba(34,197,94,0.35)' : 'rgba(239,68,68,0.35)',
    })));

    this.chart.timeScale().fitContent();
    this.volChart?.timeScale().fitContent();
  }

  destroy() {
    window.removeEventListener('resize', () => this._handleResize());
    this.chart?.remove();
    this.volChart?.remove();
    this.chart = null;
    this.volChart = null;
  }
}
