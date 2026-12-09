"""Backend market-data service: Binance public REST/WS relay + live USDT/INR FX.

Responsibilities:
- Maintain ONE upstream Binance combined WebSocket connection for all 20 curated
  USDT pairs (`@miniTicker`) plus active detail streams (`@depth20@100ms`,
  `@trade`, `@kline_<tf>`), fanning out updates to authenticated app clients.
- Proxy REST klines, exchangeInfo, 24h ticker, depth, and trades with short-TTL
  caching, in-flight request coalescing, weight tracking, and 429/418 backoff.
- Fetch live USDT/INR conversion rate (CoinGecko primary, Frankfurter fallback)
  with short-TTL caching so INR pairs are clearly labeled as converted.
- Detect stale feeds, reconnect with exponential backoff + jitter, proactively
  cycle before Binance's 24h WS limit, and fall back cleanly to simulated data
  when the upstream feed is disabled or unavailable.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx
import websockets
from websockets.exceptions import WebSocketException

from app.config import Settings
from app.utils.security import ALLOWED_TERMINAL_PAIRS, ALLOWED_TIMEFRAMES

logger = logging.getLogger(__name__)

CURATED_BASES: tuple[str, ...] = (
    "BTC",
    "ETH",
    "SOL",
    "BNB",
    "XRP",
    "DOGE",
    "ADA",
    "TRX",
    "AVAX",
    "LINK",
    "DOT",
    "LTC",
    "NEAR",
    "UNI",
    "AAVE",
    "SHIB",
    "USDC",
    "BCH",
    "XLM",
    "ATOM",
)

TIMEFRAME_TO_BINANCE: dict[str, str] = {
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "1h": "1h",
    "4h": "4h",
    "1D": "1d",
    "1W": "1w",
}

TIMEFRAME_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1D": 86400,
    "1W": 604800,
}

# Fallback metadata (used only if exchangeInfo is unreachable at boot)
_DEFAULT_SPECS: dict[str, tuple[float, float, float]] = {
    "BTC": (68500.0, 0.01, 0.00001),
    "ETH": (2450.0, 0.01, 0.0001),
    "SOL": (148.0, 0.01, 0.001),
    "BNB": (615.0, 0.01, 0.001),
    "XRP": (0.62, 0.0001, 1.0),
    "DOGE": (0.16, 0.00001, 1.0),
    "ADA": (0.45, 0.0001, 0.1),
    "TRX": (0.16, 0.0001, 0.1),
    "AVAX": (28.0, 0.01, 0.01),
    "LINK": (14.5, 0.01, 0.01),
    "DOT": (5.2, 0.001, 0.01),
    "LTC": (78.0, 0.01, 0.001),
    "NEAR": (4.8, 0.001, 0.1),
    "UNI": (8.5, 0.001, 0.01),
    "AAVE": (165.0, 0.01, 0.001),
    "SHIB": (0.000018, 0.00000001, 1.0),
    "USDC": (1.0, 0.0001, 1.0),
    "BCH": (420.0, 0.1, 0.001),
    "XLM": (0.12, 0.0001, 1.0),
    "ATOM": (5.5, 0.001, 0.01),
}

FeedStatus = Literal["connected", "reconnecting", "stale", "simulated"]
DataMode = Literal["live", "simulated"]


def parse_pair(symbol: str) -> tuple[str, str, str]:
    """Validate and split 'BTC/USDT' or 'BTC/INR' -> (base, quote, 'BTCUSDT')."""
    if symbol not in ALLOWED_TERMINAL_PAIRS:
        raise ValueError(f"Unsupported symbol: {symbol}")
    base, quote = symbol.split("/", 1)
    return base, quote, f"{base}USDT"


def map_timeframe(timeframe: str) -> str:
    """Validate and map UI timeframe to Binance kline interval."""
    if timeframe not in ALLOWED_TIMEFRAMES:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    return TIMEFRAME_TO_BINANCE[timeframe]


def _round_to_step(val: float, step: float) -> float:
    if step <= 0:
        return val
    decimals = max(0, min(10, int(round(-math.log10(step)))))
    return round(val, decimals)


@dataclass
class _ClientSub:
    queue: asyncio.Queue[dict[str, Any]]
    symbol: str = "BTC/USDT"
    timeframe: str = "1h"


@dataclass
class _CacheEntry:
    value: Any
    expires_at: float


class MarketDataService:
    """Single-upstream market data proxy, WS relay, and simulated fallback."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._http: httpx.AsyncClient | None = None
        self._running = False
        self._ws_task: asyncio.Task[None] | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._sim_task: asyncio.Task[None] | None = None

        # Connection / mode state
        self._status: FeedStatus = (
            "reconnecting"
            if settings.market_data_enabled and settings.market_data_fallback_mode == "auto"
            else "simulated"
        )
        self._mode: DataMode = (
            "live" if settings.market_data_enabled and settings.market_data_fallback_mode == "auto" else "simulated"
        )
        self._last_upstream_msg_ts: float = 0.0
        self._last_event_ts_ms: int = 0
        self._used_weight_1m: int = 0
        self._rate_limited_until: float = 0.0
        self._consecutive_ws_failures: int = 0

        # Market state keyed by base symbol ("BTC", "ETH", ...)
        self._specs: dict[str, dict[str, float]] = {
            base: {
                "tick": spec[1],
                "step": spec[2],
                "ref_price": spec[0],
            }
            for base, spec in _DEFAULT_SPECS.items()
        }
        self._tickers: dict[str, dict[str, Any]] = {}
        self._books: dict[str, dict[str, Any]] = {}
        self._trades: dict[str, list[dict[str, Any]]] = {}

        # Caches & coalescing
        self._klines_cache: dict[tuple[str, str], _CacheEntry] = {}
        self._inflight_klines: dict[tuple[str, str], asyncio.Task[list[dict[str, Any]]]] = {}
        self._fx_rate: float = 86.0
        self._fx_source: str = "fallback"
        self._fx_expires_at: float = 0.0
        self._fx_updated_at: float = 0.0
        self._inflight_fx: asyncio.Task[tuple[float, str]] | None = None

        # Connected WS clients
        self._clients: dict[int, _ClientSub] = {}
        self._next_client_id: int = 1
        self._active_ws_streams: set[str] = set()
        self._upstream_ws: Any = None
        self._ws_sub_lock = asyncio.Lock()

        self._init_default_tickers()

    def _init_default_tickers(self) -> None:
        for base, spec in _DEFAULT_SPECS.items():
            px = spec[0]
            self._tickers[base] = {
                "base": base,
                "lastPrice": px,
                "openPrice": px,
                "high24h": px * 1.012,
                "low24h": px * 0.988,
                "volBase": 1200.0,
                "volQuote": 1200.0 * px,
                "changePct": 0.0,
                "eventTimeMs": 0,
            }

    @property
    def status(self) -> FeedStatus:
        return self._status

    @property
    def mode(self) -> DataMode:
        return self._mode

    async def start(self) -> None:
        """Start HTTP client, load exchange metadata + FX, and launch WS relay."""
        if self._running:
            return
        self._running = True
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            headers={"User-Agent": "Inocys-Terminal/1.0"},
        )

        if not self._settings.market_data_enabled or self._settings.market_data_fallback_mode == "simulated":
            self._enter_simulated_mode()
        else:
            # Warm metadata, 24h tickers, and FX concurrently (best effort; non-fatal)
            await asyncio.gather(
                self._refresh_exchange_info(),
                self._refresh_24hr_tickers(),
                self._get_fx_rate(),
                return_exceptions=True,
            )
            self._ws_task = asyncio.create_task(self._upstream_ws_loop(), name="market-ws-relay")
            self._watchdog_task = asyncio.create_task(self._stale_watchdog_loop(), name="market-watchdog")

    async def stop(self) -> None:
        """Stop background tasks and close upstream connections."""
        self._running = False
        for task in (self._ws_task, self._watchdog_task, self._sim_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass  # Expected: background task cancelled during shutdown
        self._ws_task = None
        self._watchdog_task = None
        self._sim_task = None

        if self._upstream_ws is not None:
            try:
                await self._upstream_ws.close()
            except Exception as exc:
                logger.debug("Ignoring error closing upstream market WS on shutdown: %s", type(exc).__name__)
            self._upstream_ws = None

        if self._http is not None:
            await self._http.aclose()
            self._http = None

    # ── Upstream REST helpers ─────────────────────────────────────────────────

    def _is_rate_limited(self) -> bool:
        return time.monotonic() < self._rate_limited_until

    def _handle_rate_headers(self, resp: httpx.Response) -> None:
        used = resp.headers.get("X-MBX-USED-WEIGHT-1M")
        if used and used.isdigit():
            self._used_weight_1m = int(used)
        if resp.status_code in (418, 429):
            retry_after = resp.headers.get("Retry-After")
            wait_s = 30.0
            if retry_after:
                try:
                    wait_s = max(5.0, min(300.0, float(retry_after)))
                except ValueError:
                    wait_s = 30.0
            self._rate_limited_until = time.monotonic() + wait_s
            logger.warning("Binance REST rate limit (%s); backing off for %.0fs", resp.status_code, wait_s)

    async def _refresh_exchange_info(self) -> None:
        if self._http is None or self._is_rate_limited():
            return
        symbols_json = json.dumps([f"{b}USDT" for b in CURATED_BASES], separators=(",", ":"))
        try:
            resp = await self._http.get(
                f"{self._settings.binance_rest_url}/api/v3/exchangeInfo",
                params={"symbols": symbols_json},
            )
            self._handle_rate_headers(resp)
            if resp.status_code != 200:
                return
            data = resp.json()
            for sym_info in data.get("symbols", []):
                base = sym_info.get("baseAsset")
                if base not in self._specs:
                    continue
                tick = self._specs[base]["tick"]
                step = self._specs[base]["step"]
                for f in sym_info.get("filters", []):
                    if f.get("filterType") == "PRICE_FILTER" and f.get("tickSize"):
                        tick = float(f["tickSize"])
                    elif f.get("filterType") == "LOT_SIZE" and f.get("stepSize"):
                        step = float(f["stepSize"])
                self._specs[base]["tick"] = tick
                self._specs[base]["step"] = step
        except Exception as exc:
            logger.warning("exchangeInfo fetch failed: %s", type(exc).__name__)

    async def _refresh_24hr_tickers(self) -> None:
        if self._http is None or self._is_rate_limited():
            return
        symbols_json = json.dumps([f"{b}USDT" for b in CURATED_BASES], separators=(",", ":"))
        try:
            resp = await self._http.get(
                f"{self._settings.binance_rest_url}/api/v3/ticker/24hr",
                params={"symbols": symbols_json},
            )
            self._handle_rate_headers(resp)
            if resp.status_code != 200:
                return
            for item in resp.json():
                sym = item.get("symbol", "")
                if not sym.endswith("USDT"):
                    continue
                base = sym[:-4]
                if base not in self._tickers:
                    continue
                self._tickers[base] = {
                    "base": base,
                    "lastPrice": float(item.get("lastPrice", 0) or 0),
                    "openPrice": float(item.get("openPrice", 0) or 0),
                    "high24h": float(item.get("highPrice", 0) or 0),
                    "low24h": float(item.get("lowPrice", 0) or 0),
                    "volBase": float(item.get("volume", 0) or 0),
                    "volQuote": float(item.get("quoteVolume", 0) or 0),
                    "changePct": float(item.get("priceChangePercent", 0) or 0),
                    "eventTimeMs": int(item.get("closeTime", 0) or 0),
                }
        except Exception as exc:
            logger.warning("24hr ticker fetch failed: %s", type(exc).__name__)

    async def _get_fx_rate(self) -> tuple[float, str]:
        now = time.monotonic()
        if now < self._fx_expires_at and self._fx_rate > 0:
            return self._fx_rate, self._fx_source

        if self._inflight_fx and not self._inflight_fx.done():
            return await self._inflight_fx

        async def _fetch() -> tuple[float, str]:
            if self._http is None:
                return self._fx_rate, self._fx_source
            # Primary: CoinGecko tether -> inr
            try:
                r = await self._http.get(self._settings.coingecko_price_url)
                if r.status_code == 200:
                    val = float(r.json()["tether"]["inr"])
                    if 40.0 < val < 200.0:
                        self._fx_rate = val
                        self._fx_source = "CoinGecko"
                        self._fx_expires_at = time.monotonic() + self._settings.market_fx_cache_ttl_seconds
                        self._fx_updated_at = time.time()
                        return self._fx_rate, self._fx_source
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                logger.warning(
                    "CoinGecko FX fetch failed (%s: %s); falling back to Frankfurter",
                    type(exc).__name__,
                    exc,
                )
            # Fallback: Frankfurter USD -> INR
            try:
                r = await self._http.get(self._settings.frankfurter_url)
                if r.status_code == 200:
                    val = float(r.json()["rates"]["INR"])
                    if 40.0 < val < 200.0:
                        self._fx_rate = val
                        self._fx_source = "Frankfurter"
                        self._fx_expires_at = time.monotonic() + self._settings.market_fx_cache_ttl_seconds
                        self._fx_updated_at = time.time()
                        return self._fx_rate, self._fx_source
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                logger.warning(
                    "Frankfurter FX fetch failed (%s: %s); retaining cached FX rate %.2f (%s)",
                    type(exc).__name__,
                    exc,
                    self._fx_rate,
                    self._fx_source,
                )
            self._fx_expires_at = time.monotonic() + 30.0
            return self._fx_rate, self._fx_source

        self._inflight_fx = asyncio.create_task(_fetch())
        try:
            return await self._inflight_fx
        finally:
            self._inflight_fx = None

    # ── Public Data Methods ───────────────────────────────────────────────────

    def _build_pair_payload(self, base: str, quote: str, fx_rate: float) -> dict[str, Any]:
        t = self._tickers[base]
        spec = self._specs[base]
        mult = fx_rate if quote == "INR" else 1.0
        tick = spec["tick"] * (10.0 if quote == "INR" and spec["tick"] < 1 else 1.0)
        return {
            "symbol": f"{base}/{quote}",
            "base": base,
            "quote": quote,
            "lastPrice": _round_to_step(t["lastPrice"] * mult, tick),
            "changePct": round(t["changePct"], 2),
            "high24h": _round_to_step(t["high24h"] * mult, tick),
            "low24h": _round_to_step(t["low24h"] * mult, tick),
            "volBase": t["volBase"],
            "volQuote": t["volQuote"] * mult,
            "tick": tick,
            "step": spec["step"],
            "converted": quote == "INR",
        }

    def _meta_payload(self, fx_rate: float, fx_source: str) -> dict[str, Any]:
        return {
            "mode": self._mode,
            "status": self._status,
            "fxRate": round(fx_rate, 4),
            "fxSource": fx_source,
            "fxUpdatedAt": int(self._fx_updated_at) if self._fx_updated_at else None,
            "lastEventTsMs": self._last_event_ts_ms,
        }

    async def get_pairs(self) -> dict[str, Any]:
        fx_rate, fx_source = await self._get_fx_rate()
        pairs: list[dict[str, Any]] = []
        for quote in ("INR", "USDT"):
            for base in CURATED_BASES:
                pairs.append(self._build_pair_payload(base, quote, fx_rate))
        return {
            "pairs": pairs,
            **self._meta_payload(fx_rate, fx_source),
        }

    async def get_candles(self, symbol: str, timeframe: str) -> dict[str, Any]:
        base, quote, binance_sym = parse_pair(symbol)
        interval = map_timeframe(timeframe)
        fx_rate, fx_source = await self._get_fx_rate()
        mult = fx_rate if quote == "INR" else 1.0
        tick = self._specs[base]["tick"] * (10.0 if quote == "INR" and self._specs[base]["tick"] < 1 else 1.0)

        if self._mode == "simulated" or not self._settings.market_data_enabled:
            candles = self._generate_simulated_candles(base, timeframe)
        else:
            raw_candles = await self._fetch_binance_klines(binance_sym, interval, base, timeframe)
            candles = raw_candles

        if mult != 1.0:
            converted_candles = [
                {
                    "time": c["time"],
                    "open": _round_to_step(c["open"] * mult, tick),
                    "high": _round_to_step(c["high"] * mult, tick),
                    "low": _round_to_step(c["low"] * mult, tick),
                    "close": _round_to_step(c["close"] * mult, tick),
                    "volume": c["volume"],
                }
                for c in candles
            ]
        else:
            converted_candles = candles

        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "converted": quote == "INR",
            "candles": converted_candles,
            **self._meta_payload(fx_rate, fx_source),
        }

    async def _fetch_binance_klines(
        self,
        binance_sym: str,
        interval: str,
        base: str,
        timeframe: str,
    ) -> list[dict[str, Any]]:
        key = (binance_sym, interval)
        now = time.monotonic()
        cached = self._klines_cache.get(key)
        if cached and now < cached.expires_at:
            return cached.value

        inflight = self._inflight_klines.get(key)
        if inflight and not inflight.done():
            return await inflight

        async def _do_fetch() -> list[dict[str, Any]]:
            if self._http is None or self._is_rate_limited():
                if cached:
                    return cached.value
                return self._generate_simulated_candles(base, timeframe)
            try:
                resp = await self._http.get(
                    f"{self._settings.binance_rest_url}/api/v3/klines",
                    params={"symbol": binance_sym, "interval": interval, "limit": 500},
                )
                self._handle_rate_headers(resp)
                if resp.status_code != 200:
                    return cached.value if cached else self._generate_simulated_candles(base, timeframe)
                rows = resp.json()
                parsed = [
                    {
                        "time": int(row[0] // 1000),
                        "open": float(row[1]),
                        "high": float(row[2]),
                        "low": float(row[3]),
                        "close": float(row[4]),
                        "volume": float(row[5]),
                    }
                    for row in rows
                ]
                self._klines_cache[key] = _CacheEntry(
                    value=parsed,
                    expires_at=time.monotonic() + self._settings.market_klines_cache_ttl_seconds,
                )
                return parsed
            except Exception as exc:
                logger.warning("klines fetch failed (%s %s): %s", binance_sym, interval, type(exc).__name__)
                return cached.value if cached else self._generate_simulated_candles(base, timeframe)

        task = asyncio.create_task(_do_fetch())
        self._inflight_klines[key] = task
        try:
            return await task
        finally:
            self._inflight_klines.pop(key, None)

    async def get_snapshot(self, symbol: str, timeframe: str) -> dict[str, Any]:
        base, quote, binance_sym = parse_pair(symbol)
        map_timeframe(timeframe)
        fx_rate, fx_source = await self._get_fx_rate()
        mult = fx_rate if quote == "INR" else 1.0

        # Ensure we have book & trades seeded if empty
        if self._mode == "live" and self._settings.market_data_enabled:
            if base not in self._books or base not in self._trades:
                await asyncio.gather(
                    self._fetch_initial_depth(binance_sym, base),
                    self._fetch_initial_trades(binance_sym, base),
                    return_exceptions=True,
                )

        book = self._convert_book(base, mult)
        trades = self._convert_trades(base, mult)
        pair_payload = self._build_pair_payload(base, quote, fx_rate)

        return {
            "pair": pair_payload,
            "orderbook": book,
            "trades": trades,
            "converted": quote == "INR",
            **self._meta_payload(fx_rate, fx_source),
        }

    async def _fetch_initial_depth(self, binance_sym: str, base: str) -> None:
        if self._http is None or self._is_rate_limited():
            return
        try:
            resp = await self._http.get(
                f"{self._settings.binance_rest_url}/api/v3/depth",
                params={"symbol": binance_sym, "limit": 20},
            )
            self._handle_rate_headers(resp)
            if resp.status_code == 200:
                data = resp.json()
                self._books[base] = {
                    "asks": [[float(p), float(q)] for p, q in data.get("asks", [])[:15]],
                    "bids": [[float(p), float(q)] for p, q in data.get("bids", [])[:15]],
                }
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning(
                "Initial order book fetch failed for %s (%s: %s)",
                binance_sym,
                type(exc).__name__,
                exc,
            )

    async def _fetch_initial_trades(self, binance_sym: str, base: str) -> None:
        if self._http is None or self._is_rate_limited():
            return
        try:
            resp = await self._http.get(
                f"{self._settings.binance_rest_url}/api/v3/trades",
                params={"symbol": binance_sym, "limit": 30},
            )
            self._handle_rate_headers(resp)
            if resp.status_code == 200:
                items = resp.json()
                # Newest first
                self._trades[base] = [
                    {
                        "id": str(t["id"]),
                        "price": float(t["price"]),
                        "qty": float(t["qty"]),
                        "side": "sell" if t.get("isBuyerMaker") else "buy",
                        "time": int(t.get("time", 0)),
                    }
                    for t in reversed(items[-30:])
                ]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning(
                "Initial trades fetch failed for %s (%s: %s)",
                binance_sym,
                type(exc).__name__,
                exc,
            )

    def _convert_book(self, base: str, mult: float) -> dict[str, Any]:
        raw = self._books.get(base)
        spec = self._specs[base]
        tick = spec["tick"] * (10.0 if mult > 1 and spec["tick"] < 1 else 1.0)
        if not raw:
            mid = self._tickers[base]["lastPrice"] * mult
            step_px = max(tick, mid * 0.0004)
            asks = [
                {"price": _round_to_step(mid + step_px * (i + 1), tick), "qty": round(0.15 * (i + 1), 4), "total": 0.0}
                for i in range(12)
            ]
            bids = [
                {"price": _round_to_step(mid - step_px * (i + 1), tick), "qty": round(0.15 * (i + 1), 4), "total": 0.0}
                for i in range(12)
            ]
        else:
            asks = [{"price": _round_to_step(p * mult, tick), "qty": q, "total": 0.0} for p, q in raw["asks"][:12]]
            bids = [{"price": _round_to_step(p * mult, tick), "qty": q, "total": 0.0} for p, q in raw["bids"][:12]]

        cum = 0.0
        for a in asks:
            cum += a["qty"]
            a["total"] = round(cum, 5)
        cum = 0.0
        for b in bids:
            cum += b["qty"]
            b["total"] = round(cum, 5)

        best_ask = asks[0]["price"] if asks else 0.0
        best_bid = bids[0]["price"] if bids else 0.0
        spread = max(0.0, best_ask - best_bid) if (asks and bids) else 0.0
        mid = (best_ask + best_bid) / 2.0 if (asks and bids) else self._tickers[base]["lastPrice"] * mult
        return {"asks": asks, "bids": bids, "spread": spread, "midPrice": mid}

    def _convert_trades(self, base: str, mult: float) -> list[dict[str, Any]]:
        raw = self._trades.get(base, [])
        spec = self._specs[base]
        tick = spec["tick"] * (10.0 if mult > 1 and spec["tick"] < 1 else 1.0)
        return [
            {
                "id": t["id"],
                "price": _round_to_step(t["price"] * mult, tick),
                "qty": t["qty"],
                "side": t["side"],
                "time": t["time"],
            }
            for t in raw[:30]
        ]

    # ── Client WS Subscription & Fan-out ──────────────────────────────────────

    async def register_client(
        self, symbol: str = "BTC/USDT", timeframe: str = "1h"
    ) -> tuple[int, asyncio.Queue[dict[str, Any]]]:
        parse_pair(symbol)
        map_timeframe(timeframe)
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        cid = self._next_client_id
        self._next_client_id += 1
        self._clients[cid] = _ClientSub(queue=q, symbol=symbol, timeframe=timeframe)
        await self._sync_upstream_detail_streams()
        return cid, q

    async def update_client_subscription(self, client_id: int, symbol: str, timeframe: str) -> None:
        parse_pair(symbol)
        map_timeframe(timeframe)
        sub = self._clients.get(client_id)
        if sub:
            sub.symbol = symbol
            sub.timeframe = timeframe
            await self._sync_upstream_detail_streams()

    def unregister_client(self, client_id: int) -> None:
        self._clients.pop(client_id, None)

    def _desired_streams(self) -> list[str]:
        streams = [f"{b.lower()}usdt@miniTicker" for b in CURATED_BASES]
        active_pairs: set[tuple[str, str]] = set()
        for sub in self._clients.values():
            base, _, _ = parse_pair(sub.symbol)
            interval = map_timeframe(sub.timeframe)
            active_pairs.add((base.lower(), interval))
        if not active_pairs:
            active_pairs.add(("btc", "1h"))
        for base_l, interval in sorted(active_pairs):
            streams.append(f"{base_l}usdt@depth20@100ms")
            streams.append(f"{base_l}usdt@trade")
            streams.append(f"{base_l}usdt@kline_{interval}")
        return streams

    async def _sync_upstream_detail_streams(self) -> None:
        if self._upstream_ws is None:
            return
        desired = set(self._desired_streams())
        to_add = sorted(desired - self._active_ws_streams)
        to_remove = sorted(self._active_ws_streams - desired)
        # Keep base miniTickers always subscribed
        to_remove = [s for s in to_remove if not s.endswith("@miniTicker")]
        if not to_add and not to_remove:
            return
        async with self._ws_sub_lock:
            ws = self._upstream_ws
            if ws is None:
                return
            try:
                if to_add:
                    await ws.send(
                        json.dumps({"method": "SUBSCRIBE", "params": to_add, "id": int(time.time() * 1000) % 100000})
                    )
                    self._active_ws_streams.update(to_add)
                    await asyncio.sleep(0.25)
                if to_remove:
                    await ws.send(
                        json.dumps(
                            {"method": "UNSUBSCRIBE", "params": to_remove, "id": int(time.time() * 1000) % 100000}
                        )
                    )
                    self._active_ws_streams.difference_update(to_remove)
            except (WebSocketException, OSError, RuntimeError) as exc:
                logger.warning(
                    "Binance WS subscription update failed (add=%d, remove=%d): %s",
                    len(to_add),
                    len(to_remove),
                    exc,
                )

    def _broadcast_event(
        self, event: dict[str, Any], target_base: str | None = None, target_interval: str | None = None
    ) -> None:
        for sub in list(self._clients.values()):
            sub_base, sub_quote, _ = parse_pair(sub.symbol)
            if target_base and sub_base != target_base:
                continue
            if target_interval and map_timeframe(sub.timeframe) != target_interval:
                continue
            payload = event
            if sub_quote == "INR" and event.get("type") in ("kline", "depth", "trade", "ticker"):
                payload = self._convert_ws_event_to_inr(event, sub_base)
            if sub.queue.full():
                try:
                    sub.queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass  # Harmless: consumer drained queue concurrently
            try:
                sub.queue.put_nowait(payload)
            except asyncio.QueueFull:
                pass  # Harmless: drop tick for slow subscriber under backpressure

    def _convert_ws_event_to_inr(self, event: dict[str, Any], base: str) -> dict[str, Any]:
        mult = self._fx_rate
        spec = self._specs[base]
        tick = spec["tick"] * (10.0 if spec["tick"] < 1 else 1.0)
        etype = event["type"]
        if etype == "ticker":
            d = dict(event["data"])
            d["symbol"] = f"{base}/INR"
            d["lastPrice"] = _round_to_step(d["lastPrice"] * mult, tick)
            d["high24h"] = _round_to_step(d["high24h"] * mult, tick)
            d["low24h"] = _round_to_step(d["low24h"] * mult, tick)
            d["volQuote"] = d["volQuote"] * mult
            d["converted"] = True
            return {"type": "ticker", "data": d}
        if etype == "kline":
            c = dict(event["candle"])
            for k in ("open", "high", "low", "close"):
                c[k] = _round_to_step(c[k] * mult, tick)
            return {**event, "symbol": f"{base}/INR", "candle": c, "converted": True}
        if etype == "depth":
            return {
                "type": "depth",
                "symbol": f"{base}/INR",
                "orderbook": self._convert_book(base, mult),
                "converted": True,
            }
        if etype == "trade":
            t = dict(event["trade"])
            t["price"] = _round_to_step(t["price"] * mult, tick)
            return {"type": "trade", "symbol": f"{base}/INR", "trade": t, "converted": True}
        return event

    # ── Upstream WS Loop, Watchdog & Fallback ─────────────────────────────────

    async def _upstream_ws_loop(self) -> None:
        max_lifetime_s = 23 * 3600  # Proactive reconnect before Binance 24h cap
        while self._running:
            streams = self._desired_streams()
            url = f"{self._settings.binance_ws_url}/stream?streams={'/'.join(streams)}"
            try:
                self._set_status("reconnecting", "live")
                async with websockets.connect(
                    url,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=2**20,
                    close_timeout=5,
                ) as ws:
                    self._upstream_ws = ws
                    self._active_ws_streams = set(streams)
                    self._consecutive_ws_failures = 0
                    self._last_upstream_msg_ts = time.monotonic()
                    self._set_status("connected", "live")
                    logger.info("Connected to Binance public market stream (%d streams)", len(streams))
                    connected_at = time.monotonic()

                    while self._running:
                        if time.monotonic() - connected_at > max_lifetime_s:
                            logger.info("Proactive 23h WebSocket cycle")
                            break
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=30.0)
                        except asyncio.TimeoutError:
                            continue  # Expected: periodic receive timeout to check _running flag
                        self._last_upstream_msg_ts = time.monotonic()
                        if self._status != "connected":
                            self._set_status("connected", "live")
                        self._handle_upstream_message(raw)
            except asyncio.CancelledError:
                break
            except (WebSocketException, OSError, Exception) as exc:
                self._consecutive_ws_failures += 1
                logger.warning(
                    "Binance WS disconnected (%s), failure #%d",
                    type(exc).__name__,
                    self._consecutive_ws_failures,
                )
            finally:
                self._upstream_ws = None
                self._active_ws_streams.clear()

            if not self._running:
                break

            if self._consecutive_ws_failures >= 3:
                self._enter_simulated_mode(reason="feed_unavailable")
            else:
                self._set_status("reconnecting", "live")

            delay = min(60.0, 1.5 * (2 ** min(self._consecutive_ws_failures - 1, 5))) + random.uniform(0.1, 1.2)
            await asyncio.sleep(delay)

    def _handle_upstream_message(self, raw: str | bytes) -> None:
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError) as exc:
            logger.debug("Ignoring malformed upstream market WS frame: %s", exc)
            return
        stream = msg.get("stream", "")
        data = msg.get("data")
        if not stream or not isinstance(data, dict):
            return

        sym_part, _, channel = stream.partition("@")
        sym_upper = sym_part.upper()
        if not sym_upper.endswith("USDT"):
            return
        base = sym_upper[:-4]
        if base not in self._tickers:
            return

        event_ms = int(data.get("E", 0) or 0)
        if event_ms:
            self._last_event_ts_ms = event_ms

        if channel == "miniTicker":
            close_px = float(data.get("c", 0) or 0)
            open_px = float(data.get("o", 0) or 0)
            high_px = float(data.get("h", 0) or 0)
            low_px = float(data.get("l", 0) or 0)
            vol_base = float(data.get("v", 0) or 0)
            vol_quote = float(data.get("q", 0) or 0)
            change_pct = ((close_px - open_px) / open_px * 100.0) if open_px > 0 else 0.0
            self._tickers[base] = {
                "base": base,
                "lastPrice": close_px,
                "openPrice": open_px,
                "high24h": high_px,
                "low24h": low_px,
                "volBase": vol_base,
                "volQuote": vol_quote,
                "changePct": round(change_pct, 2),
                "eventTimeMs": event_ms,
            }
            # Broadcast to all clients (they show all pairs in sidebar & ticker)
            for sub in list(self._clients.values()):
                _, quote, _ = parse_pair(sub.symbol)
                pair_obj = self._build_pair_payload(base, quote, self._fx_rate)
                evt = {"type": "ticker", "data": pair_obj, "eventTimeMs": event_ms}
                if sub.queue.full():
                    try:
                        sub.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass  # Harmless: consumer drained queue concurrently
                try:
                    sub.queue.put_nowait(evt)
                except asyncio.QueueFull:
                    pass  # Harmless: drop ticker tick under backpressure

        elif channel.startswith("depth"):
            self._books[base] = {
                "asks": [[float(p), float(q)] for p, q in data.get("asks", [])[:15]],
                "bids": [[float(p), float(q)] for p, q in data.get("bids", [])[:15]],
            }
            self._broadcast_event(
                {
                    "type": "depth",
                    "symbol": f"{base}/USDT",
                    "orderbook": self._convert_book(base, 1.0),
                    "eventTimeMs": event_ms,
                },
                target_base=base,
            )

        elif channel == "trade":
            trade = {
                "id": str(data.get("t", "")),
                "price": float(data.get("p", 0) or 0),
                "qty": float(data.get("q", 0) or 0),
                "side": "sell" if data.get("m") else "buy",
                "time": int(data.get("T", event_ms) or 0),
            }
            lst = self._trades.setdefault(base, [])
            lst.insert(0, trade)
            if len(lst) > 30:
                del lst[30:]
            self._broadcast_event(
                {
                    "type": "trade",
                    "symbol": f"{base}/USDT",
                    "trade": trade,
                    "eventTimeMs": event_ms,
                },
                target_base=base,
            )

        elif channel.startswith("kline_"):
            interval = channel[len("kline_") :]
            k = data.get("k", {})
            if not k:
                return
            candle = {
                "time": int(k["t"] // 1000),
                "open": float(k["o"]),
                "high": float(k["h"]),
                "low": float(k["l"]),
                "close": float(k["c"]),
                "volume": float(k["v"]),
            }
            self._broadcast_event(
                {
                    "type": "kline",
                    "symbol": f"{base}/USDT",
                    "interval": interval,
                    "candle": candle,
                    "eventTimeMs": event_ms,
                },
                target_base=base,
                target_interval=interval,
            )

    def _set_status(self, status: FeedStatus, mode: DataMode) -> None:
        changed = (status != self._status) or (mode != self._mode)
        self._status = status
        self._mode = mode
        if changed:
            if mode == "live" and self._sim_task and not self._sim_task.done():
                self._sim_task.cancel()
            self._broadcast_event(
                {
                    "type": "status",
                    "status": self._status,
                    "mode": self._mode,
                    "fxRate": round(self._fx_rate, 4),
                    "fxSource": self._fx_source,
                }
            )

    def _enter_simulated_mode(self, reason: str = "configured") -> None:
        self._set_status("simulated", "simulated")
        if not self._sim_task or self._sim_task.done():
            self._sim_task = asyncio.create_task(self._simulated_tick_loop(), name="market-sim-fallback")
        logger.info("MarketDataService using simulated fallback (%s)", reason)

    async def _stale_watchdog_loop(self) -> None:
        while self._running:
            await asyncio.sleep(3.0)
            if self._mode == "live" and self._status == "connected" and self._last_upstream_msg_ts > 0:
                age = time.monotonic() - self._last_upstream_msg_ts
                if age > self._settings.market_stale_seconds:
                    self._set_status("stale", "live")

    async def _simulated_tick_loop(self) -> None:
        """Fallback generator only active when upstream is disabled or unavailable."""
        while self._running and self._mode == "simulated":
            await asyncio.sleep(1.0)
            now_ms = int(time.time() * 1000)
            for base in CURATED_BASES:
                t = self._tickers[base]
                px = t["lastPrice"]
                delta = px * random.uniform(-0.0012, 0.0012)
                new_px = max(self._specs[base]["tick"], px + delta)
                t["lastPrice"] = new_px
                t["high24h"] = max(t["high24h"], new_px)
                t["low24h"] = min(t["low24h"], new_px)
                t["changePct"] = round(((new_px - t["openPrice"]) / max(t["openPrice"], 1e-9)) * 100.0, 2)
                t["eventTimeMs"] = now_ms

            for sub in list(self._clients.values()):
                base, quote, _ = parse_pair(sub.symbol)
                mult = self._fx_rate if quote == "INR" else 1.0
                pair_obj = self._build_pair_payload(base, quote, self._fx_rate)
                evt = {"type": "ticker", "data": pair_obj, "eventTimeMs": now_ms}
                if not sub.queue.full():
                    try:
                        sub.queue.put_nowait(evt)
                    except asyncio.QueueFull:
                        pass  # Harmless: drop simulated ticker under backpressure
                # Also emit simulated trade + candle tick for active pair
                tf_sec = TIMEFRAME_SECONDS[sub.timeframe]
                bucket = (int(time.time()) // tf_sec) * tf_sec
                px_u = self._tickers[base]["lastPrice"]
                tick = self._specs[base]["tick"] * (10.0 if quote == "INR" and self._specs[base]["tick"] < 1 else 1.0)
                px_c = _round_to_step(px_u * mult, tick)
                candle_evt = {
                    "type": "kline",
                    "symbol": sub.symbol,
                    "interval": map_timeframe(sub.timeframe),
                    "candle": {
                        "time": bucket,
                        "open": px_c,
                        "high": px_c,
                        "low": px_c,
                        "close": px_c,
                        "volume": round(random.uniform(0.1, 3.0), 4),
                    },
                    "eventTimeMs": now_ms,
                }
                if not sub.queue.full():
                    try:
                        sub.queue.put_nowait(candle_evt)
                    except asyncio.QueueFull:
                        pass  # Harmless: drop simulated candle under backpressure

    def _generate_simulated_candles(self, base: str, timeframe: str, count: int = 180) -> list[dict[str, Any]]:
        tf_sec = TIMEFRAME_SECONDS[timeframe]
        now_bucket = (int(time.time()) // tf_sec) * tf_sec
        px = self._tickers[base]["lastPrice"]
        candles: list[dict[str, Any]] = []
        rng = random.Random(hash((base, timeframe)) & 0xFFFFFFFF)
        cur = px * 0.96
        for i in range(count):
            t = now_bucket - (count - 1 - i) * tf_sec
            o = cur
            drift = rng.uniform(-0.008, 0.0085)
            c = max(self._specs[base]["tick"], o * (1.0 + drift))
            h = max(o, c) * (1.0 + rng.uniform(0.0005, 0.004))
            low_px = min(o, c) * (1.0 - rng.uniform(0.0005, 0.004))
            candles.append(
                {
                    "time": t,
                    "open": o,
                    "high": h,
                    "low": low_px,
                    "close": c,
                    "volume": round(rng.uniform(5.0, 120.0), 3),
                }
            )
            cur = c
        return candles
