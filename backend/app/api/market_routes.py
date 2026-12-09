"""Authenticated market-data REST proxy and live WebSocket relay routes."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status

from app.config import get_settings
from app.db.models import User
from app.services.auth_service import COOKIE_NAME, decode_access_token, get_current_user
from app.services.market_data_service import MarketDataService, parse_pair, map_timeframe
from app.utils.logger import get_logger
from app.utils.security import rate_limiter

logger = get_logger(__name__)
router = APIRouter(tags=["Market"])


def _enforce_market_rate_limit(user_id: int) -> None:
    settings = get_settings()
    if not rate_limiter.allow(f"market:{user_id}", settings.market_rate_limit_rpm):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please slow down and try again shortly.",
        )


_WS_CONN_COUNTS: dict[int, int] = defaultdict(int)
_MAX_MARKET_WS_PER_USER = 5


def _get_market_service(request: Request) -> MarketDataService:
    svc = getattr(request.app.state, "market_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Market data service unavailable.",
        )
    return svc


def _validate_params(symbol: str, timeframe: str) -> None:
    try:
        parse_pair(symbol)
        map_timeframe(timeframe)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid symbol or timeframe.",
        ) from exc


@router.get("/api/market/pairs")
async def get_market_pairs(
    request: Request,
    current_user: User = Depends(get_current_user),
    svc: MarketDataService = Depends(_get_market_service),
) -> dict:
    _enforce_market_rate_limit(current_user.id)
    return await svc.get_pairs()


@router.get("/api/market/candles")
async def get_market_candles(
    request: Request,
    symbol: str = Query(default="BTC/USDT"),
    timeframe: str = Query(default="1h"),
    current_user: User = Depends(get_current_user),
    svc: MarketDataService = Depends(_get_market_service),
) -> dict:
    _enforce_market_rate_limit(current_user.id)
    _validate_params(symbol, timeframe)
    return await svc.get_candles(symbol, timeframe)


@router.get("/api/market/snapshot")
async def get_market_snapshot(
    request: Request,
    symbol: str = Query(default="BTC/USDT"),
    timeframe: str = Query(default="1h"),
    current_user: User = Depends(get_current_user),
    svc: MarketDataService = Depends(_get_market_service),
) -> dict:
    _enforce_market_rate_limit(current_user.id)
    _validate_params(symbol, timeframe)
    return await svc.get_snapshot(symbol, timeframe)


@router.websocket("/ws/market")
async def market_ws(
    ws: WebSocket,
    symbol: str = Query(default="BTC/USDT"),
    timeframe: str = Query(default="1h"),
) -> None:
    user_id: int | None = None
    token = ws.cookies.get(COOKIE_NAME)
    if not token:
        auth_header = ws.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
    if token:
        payload = decode_access_token(token)
        if payload and "sub" in payload:
            try:
                user_id = int(payload["sub"])
            except (TypeError, ValueError):
                user_id = None

    if user_id is None:
        await ws.close(code=1008, reason="Authentication required")
        return

    try:
        parse_pair(symbol)
        map_timeframe(timeframe)
    except ValueError:
        await ws.close(code=1008, reason="Unsupported market parameters")
        return

    if _WS_CONN_COUNTS[user_id] >= _MAX_MARKET_WS_PER_USER:
        await ws.close(code=1008, reason="Too many active market streams")
        return

    svc: MarketDataService | None = getattr(ws.app.state, "market_service", None)
    if svc is None:
        await ws.close(code=1013, reason="Market service unavailable")
        return

    await ws.accept()
    _WS_CONN_COUNTS[user_id] += 1
    client_id, queue = await svc.register_client(symbol=symbol, timeframe=timeframe)

    async def _sender() -> None:
        try:
            await ws.send_json(
                {
                    "type": "status",
                    "status": svc.status,
                    "mode": svc.mode,
                }
            )
            while True:
                event = await queue.get()
                await ws.send_json(event)
        except asyncio.CancelledError:
            pass  # Expected: sender task cancelled on client disconnect
        except WebSocketDisconnect:
            pass  # Expected: client closed socket while sending
        except Exception as exc:
            logger.warning(
                "Market WS sender error (client_id=%s, user_id=%s): %s",
                client_id,
                user_id,
                type(exc).__name__,
            )

    sender_task = asyncio.create_task(_sender())
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError as exc:
                logger.debug("Market WS ignored malformed JSON (client_id=%s): %s", client_id, exc)
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("action") == "subscribe":
                new_sym = msg.get("symbol", symbol)
                new_tf = msg.get("timeframe", timeframe)
                try:
                    parse_pair(new_sym)
                    map_timeframe(new_tf)
                except ValueError:
                    await ws.send_json({"type": "error", "message": "Invalid subscription parameters"})
                    continue
                symbol, timeframe = new_sym, new_tf
                await svc.update_client_subscription(client_id, symbol, timeframe)
    except WebSocketDisconnect:
        pass  # Expected: client disconnected cleanly
    except Exception as exc:
        logger.warning(
            "Market WS receive loop error (client_id=%s, user_id=%s): %s",
            client_id,
            user_id,
            type(exc).__name__,
        )
    finally:
        sender_task.cancel()
        try:
            await sender_task
        except asyncio.CancelledError:
            pass  # Expected: sender task was explicitly cancelled above
        svc.unregister_client(client_id)
        _WS_CONN_COUNTS[user_id] = max(0, _WS_CONN_COUNTS[user_id] - 1)
