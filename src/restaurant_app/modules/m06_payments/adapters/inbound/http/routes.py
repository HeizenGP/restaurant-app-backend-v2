"""Quote and administratively verify a simulated 50% advance."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header
from sqlalchemy import select

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.core.realtime import realtime_hub
from restaurant_app.modules.m01_access.public import CurrentPrincipal
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderModel
from restaurant_app.modules.m06_payments.adapters.inbound.http.dependencies import (
    AdvanceAdmin,
    Cashier,
    get_advance_handler,
    verify_advance_handler,
)
from restaurant_app.modules.m06_payments.adapters.inbound.http.schemas import (
    AdvanceSummaryResponse,
    SettleAdvanceToCashRequest,
)
from restaurant_app.modules.m06_payments.adapters.outbound.cash_shifts import require_open_shift
from restaurant_app.modules.m06_payments.adapters.outbound.models import PaymentModel
from restaurant_app.modules.m06_payments.domain.errors import (
    InvalidPaymentRequestError,
    PaymentConflictError,
    PaymentNotFoundError,
)
from restaurant_app.modules.m06_payments.domain.payment_methods import ALLOWED_METHODS

router = APIRouter(prefix="/orders", tags=["M06 advances"])
RequestKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.get("/{order_id}/advance", response_model=AdvanceSummaryResponse)
async def get_order_advance(
    order_id: UUID, actor: CurrentPrincipal, session: DatabaseSession
) -> AdvanceSummaryResponse:
    summary = await get_advance_handler(session)(actor=actor, order_id=order_id)
    return AdvanceSummaryResponse.from_domain(summary)


@router.post("/{order_id}/advance/verify", response_model=AdvanceSummaryResponse)
async def verify_order_advance(
    order_id: UUID,
    request_key: RequestKey,
    actor: AdvanceAdmin,
    session: DatabaseSession,
) -> AdvanceSummaryResponse:
    summary = await verify_advance_handler(session)(
        actor=actor, order_id=order_id, request_key=request_key
    )
    await realtime_hub.notify_order_event_from_db(
        session,
        "payment.updated",
        order_id=order_id,
        extra={"kind": "ADVANCE"},
    )
    return AdvanceSummaryResponse.from_domain(summary)


@router.post("/{order_id}/advance/settle-to-cash", response_model=AdvanceSummaryResponse)
async def settle_advance_to_cash(
    order_id: UUID,
    body: SettleAdvanceToCashRequest,
    actor: Cashier,
    session: DatabaseSession,
) -> AdvanceSummaryResponse:
    """Manually attribute a verified 50% advance to the open cash shift (e.g. customer no-show)."""
    method = body.method_code.strip().upper()
    if method not in ALLOWED_METHODS:
        raise InvalidPaymentRequestError("method_code must be EFECTIVO, YAPE, PLIN or TARJETA")

    order = await session.get(OrderModel, order_id)
    if order is None:
        raise PaymentNotFoundError("Order not found")

    advance = (
        await session.scalars(
            select(PaymentModel).where(
                PaymentModel.order_id == order_id,
                PaymentModel.kind == "ADVANCE",
            )
        )
    ).one_or_none()
    if advance is None:
        raise PaymentConflictError("Este pedido no tiene un anticipo verificado.")

    if advance.cash_shift_id is None:
        shift = await require_open_shift(session)
        advance.cash_shift_id = shift.id
        advance.method_code = method

    if body.cancel_order and order.status in {"REQUESTED", "APPROVED", "CONFIRMED"}:
        order.status = "CANCELLED"
        order.version += 1

    await session.flush()
    await realtime_hub.notify_order_event_from_db(
        session,
        "payment.updated",
        order_id=order_id,
        extra={"kind": "ADVANCE_SETTLED"},
    )
    summary = await get_advance_handler(session)(actor=actor, order_id=order_id)
    return AdvanceSummaryResponse.from_domain(summary)
