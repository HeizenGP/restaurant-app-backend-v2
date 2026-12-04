"""In-memory WebSocket hub for real-time order, kitchen, and payment updates."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import WebSocket
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger("restaurant_app.realtime")


class RealtimeHub:
    """Broadcasts domain events to connected staff and order-owning customers."""

    def __init__(self) -> None:
        self._staff_sockets: set[WebSocket] = set()
        self._owner_sockets: dict[str, set[WebSocket]] = defaultdict(set)

    @property
    def staff_connection_count(self) -> int:
        return len(self._staff_sockets)

    @property
    def has_customer_subscribers(self) -> bool:
        return any(self._owner_sockets.values())

    @staticmethod
    def _owner_keys(
        *,
        user_id: UUID | str | None = None,
        guest_session_id: UUID | str | None = None,
    ) -> list[str]:
        keys: list[str] = []
        if user_id is not None:
            keys.append(f"user:{user_id}")
        if guest_session_id is not None:
            keys.append(f"guest:{guest_session_id}")
        return keys

    def connect(
        self,
        websocket: WebSocket,
        *,
        is_staff: bool,
        user_id: UUID | str | None = None,
        guest_session_id: UUID | str | None = None,
    ) -> None:
        if is_staff:
            self._staff_sockets.add(websocket)
        for key in self._owner_keys(user_id=user_id, guest_session_id=guest_session_id):
            self._owner_sockets[key].add(websocket)

    def disconnect(
        self,
        websocket: WebSocket,
        *,
        user_id: UUID | str | None = None,
        guest_session_id: UUID | str | None = None,
    ) -> None:
        self._staff_sockets.discard(websocket)
        keys = self._owner_keys(user_id=user_id, guest_session_id=guest_session_id)
        if keys:
            for key in keys:
                sockets = self._owner_sockets.get(key)
                if sockets is not None:
                    sockets.discard(websocket)
                    if not sockets:
                        self._owner_sockets.pop(key, None)
            return
        empty_keys: list[str] = []
        for key, sockets in self._owner_sockets.items():
            sockets.discard(websocket)
            if not sockets:
                empty_keys.append(key)
        for key in empty_keys:
            self._owner_sockets.pop(key, None)

    async def _send_many(
        self,
        sockets: set[WebSocket],
        message: dict[str, Any],
    ) -> None:
        if not sockets:
            return
        stale: list[WebSocket] = []
        for ws in list(sockets):
            try:
                await ws.send_json(message)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.disconnect(ws)

    async def broadcast_staff(
        self,
        event: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        if not self._staff_sockets:
            return
        message = {
            "event": event,
            "data": data or {},
            "timestamp": datetime.now(UTC).isoformat(),
        }
        await self._send_many(self._staff_sockets, message)

    async def notify_order_event(
        self,
        event: str,
        *,
        order_id: UUID | str,
        customer_user_id: UUID | str | None = None,
        guest_session_id: UUID | str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Notify all connected staff and (when provided) the order's customer."""
        payload: dict[str, Any] = {"order_id": str(order_id)}
        if extra:
            payload.update(extra)
        message = {
            "event": event,
            "data": payload,
            "timestamp": datetime.now(UTC).isoformat(),
        }

        targets: set[WebSocket] = set(self._staff_sockets)
        for key in self._owner_keys(
            user_id=customer_user_id,
            guest_session_id=guest_session_id,
        ):
            targets.update(self._owner_sockets.get(key, ()))
        if not targets:
            return
        await self._send_many(targets, message)

    async def notify_order_event_from_db(
        self,
        session: AsyncSession,
        event: str,
        *,
        order_id: UUID,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Resolve order owner only if customer subscribers exist, then broadcast."""
        customer_user_id: UUID | None = None
        guest_session_id: UUID | None = None
        if self.has_customer_subscribers:
            from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderModel

            row = (
                await session.execute(
                    select(OrderModel.customer_user_id, OrderModel.guest_session_id).where(
                        OrderModel.id == order_id
                    )
                )
            ).one_or_none()
            if row is not None:
                customer_user_id, guest_session_id = row
        await self.notify_order_event(
            event,
            order_id=order_id,
            customer_user_id=customer_user_id,
            guest_session_id=guest_session_id,
            extra=extra,
        )


realtime_hub = RealtimeHub()
