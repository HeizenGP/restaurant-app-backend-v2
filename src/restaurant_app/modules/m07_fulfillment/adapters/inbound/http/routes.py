"""M07 service, handover, closure, and composed order-tracking routes."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.core.realtime import realtime_hub
from restaurant_app.modules.m01_access.public import CurrentPrincipal
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderModel
from restaurant_app.modules.m07_fulfillment.adapters.inbound.http.dependencies import (
    FulfillmentAdmin,
    ServiceWaiter,
    close_order_handler,
    get_tracking_handler,
    record_fulfillment_handler,
)
from restaurant_app.modules.m07_fulfillment.adapters.inbound.http.schemas import (
    FulfillmentResponse,
    TrackingResponse,
)
from restaurant_app.modules.m07_fulfillment.domain.entities import FulfillmentKind

router = APIRouter(prefix="/orders", tags=["M07 fulfillment"])
RequestKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.post("/{order_id}/serve", response_model=FulfillmentResponse)
async def serve_order(
    order_id: UUID, request_key: RequestKey, actor: ServiceWaiter, session: DatabaseSession
) -> FulfillmentResponse:
    fulfillment = await record_fulfillment_handler(session, kind=FulfillmentKind.SERVED)(
        actor=actor, order_id=order_id, request_key=request_key
    )
    await realtime_hub.notify_order_event_from_db(
        session,
        "order.updated",
        order_id=order_id,
        extra={"fulfillment": FulfillmentKind.SERVED.value},
    )
    return FulfillmentResponse.from_domain(fulfillment)


@router.post("/{order_id}/pickup", response_model=FulfillmentResponse)
async def record_pickup(
    order_id: UUID, request_key: RequestKey, actor: FulfillmentAdmin, session: DatabaseSession
) -> FulfillmentResponse:
    fulfillment = await record_fulfillment_handler(session, kind=FulfillmentKind.PICKED_UP)(
        actor=actor, order_id=order_id, request_key=request_key
    )
    await realtime_hub.notify_order_event_from_db(
        session,
        "order.updated",
        order_id=order_id,
        extra={"fulfillment": FulfillmentKind.PICKED_UP.value},
    )
    return FulfillmentResponse.from_domain(fulfillment)


class DispatchDeliveryRequest(BaseModel):
    driver_name: str = Field(min_length=1, max_length=120)


@router.post("/{order_id}/dispatch", response_model=TrackingResponse)
async def dispatch_delivery(
    order_id: UUID,
    body: DispatchDeliveryRequest,
    actor: FulfillmentAdmin,
    session: DatabaseSession,
) -> TrackingResponse:
    """Assign a delivery driver and mark a ready Delivery order as IN_DELIVERY."""
    driver = body.driver_name.strip()
    if not driver:
        raise HTTPException(status_code=422, detail="Ingresa el nombre del repartidor.")
    order = await session.get(OrderModel, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Pedido no encontrado.")
    if order.modality != "DELIVERY":
        raise HTTPException(
            status_code=409,
            detail="Solo los pedidos de Delivery pueden enviarse a reparto.",
        )
    if order.status != "CONFIRMED":
        raise HTTPException(
            status_code=409,
            detail="El pedido debe estar confirmado para enviarse a reparto.",
        )
    order.delivery_driver_name = driver
    order.dispatched_at = datetime.now(UTC)
    order.version += 1
    await session.flush()
    await realtime_hub.notify_order_event(
        "order.updated",
        order_id=order.id,
        customer_user_id=order.customer_user_id,
        guest_session_id=order.guest_session_id,
        extra={"stage": "IN_DELIVERY", "driver_name": driver},
    )
    tracking = await get_tracking_handler(session)(actor=actor, order_id=order_id)
    return TrackingResponse.from_domain(tracking)


@router.post("/{order_id}/deliver", response_model=FulfillmentResponse)
async def record_delivery(
    order_id: UUID, request_key: RequestKey, actor: FulfillmentAdmin, session: DatabaseSession
) -> FulfillmentResponse:
    fulfillment = await record_fulfillment_handler(session, kind=FulfillmentKind.DELIVERED)(
        actor=actor, order_id=order_id, request_key=request_key
    )
    await realtime_hub.notify_order_event_from_db(
        session,
        "order.updated",
        order_id=order_id,
        extra={"fulfillment": FulfillmentKind.DELIVERED.value},
    )
    return FulfillmentResponse.from_domain(fulfillment)


@router.post("/{order_id}/close", response_model=TrackingResponse)
async def close_order(
    order_id: UUID, request_key: RequestKey, actor: FulfillmentAdmin, session: DatabaseSession
) -> TrackingResponse:
    await close_order_handler(session)(actor=actor, order_id=order_id, request_key=request_key)
    await realtime_hub.notify_order_event_from_db(
        session,
        "order.updated",
        order_id=order_id,
        extra={"status": "CLOSED"},
    )
    tracking = await get_tracking_handler(session)(actor=actor, order_id=order_id)
    return TrackingResponse.from_domain(tracking)


@router.get("/{order_id}/tracking", response_model=TrackingResponse)
async def get_tracking(
    order_id: UUID, actor: CurrentPrincipal, session: DatabaseSession
) -> TrackingResponse:
    tracking = await get_tracking_handler(session)(actor=actor, order_id=order_id)
    return TrackingResponse.from_domain(tracking)
