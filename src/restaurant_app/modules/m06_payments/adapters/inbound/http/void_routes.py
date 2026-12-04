"""Supervised voids for the current shift before an order or account is closed."""

from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.modules.m01_access.public import AuthorizeRoles, CurrentPrincipal, RoleCode
from restaurant_app.modules.m03_tables.adapters.outbound.models import TableAccountModel
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderModel
from restaurant_app.modules.m06_payments.adapters.outbound.cash_shifts import require_open_shift
from restaurant_app.modules.m06_payments.adapters.outbound.models import (
    PaymentModel,
    PaymentVoidModel,
)
from restaurant_app.modules.m06_payments.adapters.outbound.table_account_repository import (
    SqlAlchemyTableAccountRepository,
)
from restaurant_app.modules.m06_payments.domain.errors import (
    PaymentConflictError,
    PaymentNotFoundError,
)

router = APIRouter(prefix="/payments", tags=["M06 payments"])


class VoidPaymentRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    reason: str = Field(min_length=5, max_length=300)


@router.post("/{payment_id}/void", status_code=204)
async def void_payment(
    payment_id: UUID,
    body: VoidPaymentRequest,
    actor: CurrentPrincipal,
    session: DatabaseSession,
) -> Response:
    AuthorizeRoles(RoleCode.SUPER_ADMIN)(actor)
    assert actor.user_id is not None
    payment = await session.get(PaymentModel, payment_id)
    if payment is None:
        raise PaymentNotFoundError("No se encontró el cobro")
    if payment.kind != "COLLECTION" or payment.cash_shift_id is None:
        raise PaymentConflictError("Solo se pueden anular cobros registrados en caja")
    if await session.get(PaymentVoidModel, payment_id) is not None:
        return Response(status_code=204)

    if payment.table_account_id is not None:
        account = await session.get(TableAccountModel, payment.table_account_id)
        if account is None or account.status != "OPEN":
            raise PaymentConflictError("La cuenta ya está cerrada. Requiere una devolución externa")
        state = await SqlAlchemyTableAccountRepository(session).open_account_state(account.table_id)
        if state.id != account.id:
            raise PaymentConflictError("La cuenta ya cambió")
    else:
        order = await session.scalar(
            select(OrderModel).where(OrderModel.id == payment.order_id).with_for_update()
        )
        if order is None or order.status != "CONFIRMED":
            raise PaymentConflictError("El pedido ya está cerrado. Requiere una devolución externa")

    shift = await require_open_shift(session)
    if shift.id != payment.cash_shift_id:
        raise PaymentConflictError("El cobro no pertenece al turno abierto")
    # A mixed checkout with item allocations must be reversed as a whole.
    targets = [payment.id]
    if payment.allocation_request_id is not None:
        targets = list(
            await session.scalars(
                select(PaymentModel.id).where(
                    PaymentModel.allocation_request_id == payment.allocation_request_id
                )
            )
        )
    existing = set(
        await session.scalars(
            select(PaymentVoidModel.payment_id).where(PaymentVoidModel.payment_id.in_(targets))
        )
    )
    session.add_all(
        PaymentVoidModel(payment_id=target, actor_id=actor.user_id, reason=body.reason)
        for target in targets
        if target not in existing
    )
    await session.flush()
    return Response(status_code=204)
