"""Tests for MarketDataService and /api/market/* + /ws/market routes."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.services.market_data_service import MarketDataService, map_timeframe, parse_pair
from main import create_app


def _make_settings(**overrides):
    base = get_settings()
    return base.model_copy(update=overrides)


def test_allow_lists():
    assert parse_pair("BTC/USDT") == ("BTC", "USDT", "BTCUSDT")
    assert parse_pair("ETH/INR") == ("ETH", "INR", "ETHUSDT")
    assert map_timeframe("1D") == "1d"
    assert map_timeframe("1W") == "1w"

    with pytest.raises(ValueError):
        parse_pair("PEPE/USDT")
    with pytest.raises(ValueError):
        parse_pair("BTC/EUR")
    with pytest.raises(ValueError):
        map_timeframe("3m")


def test_rate_limit_backoff_and_headers():
    svc = MarketDataService(_make_settings())
    resp = httpx.Response(
        429,
        headers={"Retry-After": "12", "X-MBX-USED-WEIGHT-1M": "5950"},
    )
    svc._handle_rate_headers(resp)
    assert svc._used_weight_1m == 5950
    assert svc._is_rate_limited() is True


@pytest.mark.asyncio
async def test_mocked_upstream_messages_and_inr_conversion():
    svc = MarketDataService(_make_settings(market_data_enabled=True))
    svc._fx_rate = 90.0
    svc._fx_source = "CoinGecko"
    svc._fx_expires_at = time.monotonic() + 120

    cid, q = await svc.register_client(symbol="BTC/INR", timeframe="1h")
    try:
        # 1. miniTicker
        svc._handle_upstream_message(
            json.dumps(
                {
                    "stream": "btcusdt@miniTicker",
                    "data": {
                        "E": 1700000000000,
                        "c": "70000.00",
                        "o": "68000.00",
                        "h": "71000.00",
                        "l": "67500.00",
                        "v": "1200.5",
                        "q": "84000000.0",
                    },
                }
            )
        )
        evt = await asyncio.wait_for(q.get(), timeout=1.0)
        assert evt["type"] == "ticker"
        assert evt["data"]["symbol"] == "BTC/INR"
        assert evt["data"]["converted"] is True
        assert evt["data"]["lastPrice"] == pytest.approx(70000.0 * 90.0, rel=1e-4)

        # 2. depth20
        svc._handle_upstream_message(
            json.dumps(
                {
                    "stream": "btcusdt@depth20@100ms",
                    "data": {
                        "E": 1700000000100,
                        "asks": [["70001.0", "0.5"]],
                        "bids": [["69999.0", "0.8"]],
                    },
                }
            )
        )
        evt = await asyncio.wait_for(q.get(), timeout=1.0)
        assert evt["type"] == "depth"
        assert evt["symbol"] == "BTC/INR"
        assert evt["orderbook"]["asks"][0]["price"] == pytest.approx(70001.0 * 90.0, rel=1e-4)

        # 3. trade
        svc._handle_upstream_message(
            json.dumps(
                {
                    "stream": "btcusdt@trade",
                    "data": {
                        "E": 1700000000200,
                        "t": 12345,
                        "p": "70000.5",
                        "q": "0.1",
                        "m": False,
                        "T": 1700000000200,
                    },
                }
            )
        )
        evt = await asyncio.wait_for(q.get(), timeout=1.0)
        assert evt["type"] == "trade"
        assert evt["trade"]["side"] == "buy"
        assert evt["trade"]["price"] == pytest.approx(70000.5 * 90.0, rel=1e-4)

        # 4. kline
        svc._handle_upstream_message(
            json.dumps(
                {
                    "stream": "btcusdt@kline_1h",
                    "data": {
                        "E": 1700000000300,
                        "k": {
                            "t": 1700000000000,
                            "o": "69900",
                            "h": "70100",
                            "l": "69800",
                            "c": "70050",
                            "v": "42.5",
                        },
                    },
                }
            )
        )
        evt = await asyncio.wait_for(q.get(), timeout=1.0)
        assert evt["type"] == "kline"
        assert evt["candle"]["close"] == pytest.approx(70050.0 * 90.0, rel=1e-4)
    finally:
        svc.unregister_client(cid)


@pytest.mark.asyncio
async def test_stale_detection_and_simulated_fallback():
    svc = MarketDataService(_make_settings(market_stale_seconds=5))
    svc._mode = "live"
    svc._status = "connected"
    svc._last_upstream_msg_ts = time.monotonic() - 10.0

    # Run one watchdog check manually
    age = time.monotonic() - svc._last_upstream_msg_ts
    if age > svc._settings.market_stale_seconds:
        svc._set_status("stale", "live")
    assert svc.status == "stale"

    # Simulated fallback
    svc._enter_simulated_mode("test")
    assert svc.mode == "simulated"
    assert svc.status == "simulated"
    if svc._sim_task:
        svc._sim_task.cancel()
        try:
            await svc._sim_task
        except asyncio.CancelledError:
            pass


@pytest.mark.asyncio
async def test_klines_request_coalescing():
    call_count = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.05)
        return httpx.Response(
            200,
            json=[[1700000000000, "68000", "68500", "67900", "68200", "10.5"]],
        )

    transport = httpx.MockTransport(handler)
    svc = MarketDataService(_make_settings())
    svc._http = httpx.AsyncClient(transport=transport)
    svc._fx_rate = 90.0
    svc._fx_expires_at = time.monotonic() + 120
    try:
        r1, r2 = await asyncio.gather(
            svc.get_candles("BTC/USDT", "1h"),
            svc.get_candles("BTC/USDT", "1h"),
        )
        assert call_count == 1
        assert len(r1["candles"]) == 1
        assert r2["candles"][0]["close"] == 68200.0
    finally:
        await svc._http.aclose()


def test_market_routes_auth_and_allow_list():
    app = create_app()
    client = TestClient(app)

    # Unauthenticated -> 401
    r = client.get("/api/market/pairs")
    assert r.status_code == 401

    # Register & login
    username = f"mktuser_{int(time.time() * 1000)}"
    reg = client.post("/api/auth/register", json={"username": username, "password": "Password123!"})
    assert reg.status_code in (200, 201)

    # Invalid symbol -> 400
    bad = client.get("/api/market/candles?symbol=FAKE/USDT&timeframe=1h")
    assert bad.status_code == 400

    # Invalid timeframe -> 400
    bad_tf = client.get("/api/market/snapshot?symbol=BTC/USDT&timeframe=99m")
    assert bad_tf.status_code == 400
