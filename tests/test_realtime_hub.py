"""Unit tests for the in-memory WebSocket RealtimeHub."""

from __future__ import annotations

from uuid import uuid4

import pytest

from restaurant_app.core.realtime import RealtimeHub


class _FakeWebSocket:
    def __init__(self, *, fail_on_send: bool = False) -> None:
        self.messages: list[dict] = []
        self.fail_on_send = fail_on_send

    async def send_json(self, data: dict) -> None:
        if self.fail_on_send:
            raise RuntimeError("socket closed")
        self.messages.append(data)


@pytest.mark.asyncio
async def test_notify_order_event_reaches_staff_and_owner_only() -> None:
    hub = RealtimeHub()
    staff_ws = _FakeWebSocket()
    owner_id = uuid4()
    other_id = uuid4()
    owner_ws = _FakeWebSocket()
    other_ws = _FakeWebSocket()

    hub.connect(staff_ws, is_staff=True, user_id=uuid4())  # type: ignore[arg-type]
    hub.connect(owner_ws, is_staff=False, user_id=owner_id)  # type: ignore[arg-type]
    hub.connect(other_ws, is_staff=False, user_id=other_id)  # type: ignore[arg-type]

    order_id = uuid4()
    await hub.notify_order_event(
        "order.updated",
        order_id=order_id,
        customer_user_id=owner_id,
        extra={"status": "CONFIRMED"},
    )

    assert len(staff_ws.messages) == 1
    assert staff_ws.messages[0]["event"] == "order.updated"
    assert staff_ws.messages[0]["data"]["order_id"] == str(order_id)
    assert len(owner_ws.messages) == 1
    assert owner_ws.messages[0]["data"]["status"] == "CONFIRMED"
    assert other_ws.messages == []


@pytest.mark.asyncio
async def test_notify_order_event_reaches_guest_and_prunes_stale_sockets() -> None:
    hub = RealtimeHub()
    stale_staff = _FakeWebSocket(fail_on_send=True)
    guest_session_id = uuid4()
    guest_ws = _FakeWebSocket()

    hub.connect(stale_staff, is_staff=True, user_id=uuid4())  # type: ignore[arg-type]
    hub.connect(guest_ws, is_staff=False, guest_session_id=guest_session_id)  # type: ignore[arg-type]

    await hub.notify_order_event(
        "kitchen.updated",
        order_id=uuid4(),
        guest_session_id=guest_session_id,
    )

    assert len(guest_ws.messages) == 1
    assert guest_ws.messages[0]["event"] == "kitchen.updated"
    assert hub.staff_connection_count == 0
