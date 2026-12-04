"""Authenticated WebSocket endpoint for staff and customer real-time updates."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from restaurant_app.core.config import Settings, get_settings
from restaurant_app.core.database import DatabaseResources
from restaurant_app.core.realtime import realtime_hub
from restaurant_app.modules.m01_access.adapters.inbound.http.dependencies import (
    build_token_provider,
)
from restaurant_app.modules.m01_access.adapters.outbound import (
    SqlAlchemySessionRepository,
    SqlAlchemyUserRepository,
)
from restaurant_app.modules.m01_access.application.use_cases.authenticate_request import (
    AuthenticateRequest,
)
from restaurant_app.modules.m01_access.domain.entities import Principal, RoleCode, SessionKind

logger = logging.getLogger("restaurant_app.realtime")

router = APIRouter(tags=["Realtime"])


def _extract_token(websocket: WebSocket) -> str | None:
    token = websocket.query_params.get("token")
    if token and token.strip():
        return token.strip()
    auth = websocket.headers.get("authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


async def _authenticate_websocket(websocket: WebSocket) -> Principal | None:
    token = _extract_token(websocket)
    if not token:
        return None
    settings: Settings = getattr(websocket.app.state, "settings", None) or get_settings()
    resources: DatabaseResources | None = getattr(websocket.app.state, "database", None)
    if resources is None:
        return None
    try:
        async with resources.session_factory() as session:
            principal = await AuthenticateRequest(
                SqlAlchemyUserRepository(session),
                SqlAlchemySessionRepository(session),
                build_token_provider(settings),
            )(token)
            return principal
    except Exception:
        return None


@router.websocket("/ws/realtime")
async def realtime_websocket(websocket: WebSocket) -> None:
    """Authenticate and keep a lightweight real-time event stream open."""
    principal = await _authenticate_websocket(websocket)
    if principal is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    is_staff = principal.has_any_role(
        RoleCode.ADMIN,
        RoleCode.WAITER,
        RoleCode.KITCHEN,
        RoleCode.CASHIER,
    )
    guest_session_id = (
        principal.session_id if principal.kind == SessionKind.GUEST else None
    )
    await websocket.accept()
    realtime_hub.connect(
        websocket,
        is_staff=is_staff,
        user_id=principal.user_id,
        guest_session_id=guest_session_id,
    )

    try:
        await websocket.send_json(
            {
                "event": "connected",
                "data": {"scope": "staff" if is_staff else "customer"},
            }
        )
        while True:
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), timeout=30.0)
            except TimeoutError:
                await websocket.send_json({"event": "ping", "data": {}})
                continue
            if raw.strip().lower() == "ping":
                await websocket.send_json({"event": "pong", "data": {}})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("Realtime socket closed unexpectedly: %s", exc)
    finally:
        realtime_hub.disconnect(
            websocket,
            user_id=principal.user_id,
            guest_session_id=guest_session_id,
        )
