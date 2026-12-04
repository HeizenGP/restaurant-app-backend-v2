"""Cashier collection endpoints — RF-M06-01, 05, 06."""

import csv
import io
from collections.abc import AsyncIterator
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Select, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from restaurant_app.core.dependencies import DatabaseSession, get_db_session
from restaurant_app.core.realtime import realtime_hub
from restaurant_app.modules.m01_access.adapters.outbound.models import UserModel
from restaurant_app.modules.m01_access.public import CurrentPrincipal
from restaurant_app.modules.m03_tables.adapters.outbound.models import (
    RestaurantTableModel,
    TableAccountModel,
)
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderModel
from restaurant_app.modules.m06_payments.adapters.inbound.http.dependencies import (
    Cashier,
    get_payment_summary_handler,
    get_table_account_handler,
    record_collection_handler,
    record_table_account_payment_handler,
)
from restaurant_app.modules.m06_payments.adapters.inbound.http.schemas import (
    PaymentSummaryResponse,
    RecordCollectionRequest,
    StaffTableOverviewResponse,
    TableAccountSummaryResponse,
    TableCheckoutRequest,
)
from restaurant_app.modules.m06_payments.adapters.outbound.models import (
    CashShiftModel,
    PaymentModel,
    PaymentVoidModel,
)
from restaurant_app.modules.m06_payments.adapters.outbound.table_account_repository import (
    SqlAlchemyTableAccountRepository,
)
from restaurant_app.modules.m06_payments.adapters.outbound.table_overview import (
    SqlAlchemyTableOverviewReader,
)
from restaurant_app.modules.m06_payments.application.use_cases.get_table_account.handler import (
    ListTableOverviews,
)
from restaurant_app.modules.m06_payments.application.use_cases.record_table_account_payment.checkout import (
    RecordTableCheckout,
)
from restaurant_app.modules.m06_payments.domain.errors import InvalidPaymentRequestError

collection_router = APIRouter(prefix="/orders", tags=["M06 cashier"])
payments_router = APIRouter(prefix="/payments", tags=["M06 payments"])
table_accounts_router = APIRouter(prefix="/tables", tags=["M06 table accounts"])
RequestKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


class PaymentRecordResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    order_id: str | None
    table_account_id: str | None = None
    kind: str
    amount: float
    method_code: str | None = None
    reference_code: str | None = None
    recorded_by_user_id: str
    recorded_at: str
    cashier_name: str | None = None
    table_code: str | None = None
    cash_shift_id: UUID | None = None
    is_void: bool = False
    void_reason: str | None = None
    can_void: bool = False


class PaymentHistoryQuery(BaseModel):
    limit: int = Field(default=100, ge=1, le=200)
    offset: int = Field(default=0, ge=0)
    since: date | None = None
    until: date | None = None
    method: Literal["EFECTIVO", "YAPE", "PLIN", "TARJETA"] | None = None
    kind: Literal["ADVANCE", "COLLECTION"] | None = None
    resource_id: UUID | None = None
    is_void: bool | None = None
    cash_shift_id: UUID | None = None
    current_shift: bool = False
    table_code: str | None = Field(default=None, max_length=128)
    reference_code: str | None = Field(default=None, max_length=128)


class PaymentMethodTotal(BaseModel):
    method_code: str | None
    amount: Decimal


def _payment_history(query: PaymentHistoryQuery) -> Select:
    if (query.since and query.until and query.until < query.since) or query.until == date.max:
        raise HTTPException(422, "El periodo indicado es inválido")
    lima = ZoneInfo("America/Lima")
    statement = (
        select(
            PaymentModel,
            UserModel.display_name,
            RestaurantTableModel.code,
            PaymentVoidModel.reason,
            CashShiftModel.closed_at,
            OrderModel.status,
            TableAccountModel.status,
        )
        .select_from(PaymentModel)
        .join(UserModel, UserModel.id == PaymentModel.recorded_by_user_id)
        .outerjoin(OrderModel, OrderModel.id == PaymentModel.order_id)
        .outerjoin(TableAccountModel, TableAccountModel.id == PaymentModel.table_account_id)
        .outerjoin(
            RestaurantTableModel,
            or_(
                RestaurantTableModel.id == OrderModel.table_id,
                RestaurantTableModel.id == TableAccountModel.table_id,
            ),
        )
        .outerjoin(CashShiftModel, CashShiftModel.id == PaymentModel.cash_shift_id)
        .outerjoin(PaymentVoidModel, PaymentVoidModel.payment_id == PaymentModel.id)
    )
    if query.since:
        statement = statement.where(
            PaymentModel.recorded_at >= datetime.combine(query.since, time.min, lima)
        )
    if query.until:
        statement = statement.where(
            PaymentModel.recorded_at
            < datetime.combine(query.until + timedelta(days=1), time.min, lima)
        )
    if query.method:
        statement = statement.where(PaymentModel.method_code == query.method)
    if query.kind:
        statement = statement.where(PaymentModel.kind == query.kind)
    if query.is_void is not None:
        statement = statement.where(
            PaymentVoidModel.payment_id.is_not(None)
            if query.is_void
            else PaymentVoidModel.payment_id.is_(None)
        )
    if query.cash_shift_id:
        statement = statement.where(PaymentModel.cash_shift_id == query.cash_shift_id)
    if query.current_shift:
        open_shift_id = (
            select(CashShiftModel.id).where(CashShiftModel.closed_at.is_(None)).scalar_subquery()
        )
        statement = statement.where(PaymentModel.cash_shift_id == open_shift_id)
    if query.table_code and (code := query.table_code.strip()):
        statement = statement.where(RestaurantTableModel.code.icontains(code, autoescape=True))
    if query.reference_code and (reference := query.reference_code.strip()):
        statement = statement.where(
            PaymentModel.reference_code.icontains(reference, autoescape=True)
        )
    if query.resource_id:
        statement = statement.where(
            or_(
                PaymentModel.id == query.resource_id,
                PaymentModel.order_id == query.resource_id,
                PaymentModel.table_account_id == query.resource_id,
            )
        )
    return statement


@payments_router.get("/totals", response_model=list[PaymentMethodTotal])
async def payment_history_totals(
    actor: Cashier,
    session: DatabaseSession,
    query: Annotated[PaymentHistoryQuery, Query()],
) -> list[PaymentMethodTotal]:
    net_amount = case((PaymentVoidModel.payment_id.is_(None), PaymentModel.amount), else_=0)
    statement = (
        _payment_history(query)
        .with_only_columns(PaymentModel.method_code, func.sum(net_amount))
        .group_by(PaymentModel.method_code)
    )
    return [
        PaymentMethodTotal(method_code=method, amount=amount)
        for method, amount in (await session.execute(statement)).all()
    ]


def _csv_cell(value: object) -> object:
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


async def _payment_report_csv(session: AsyncSession, statement: Select) -> AsyncIterator[str]:
    statement = statement.order_by(
        PaymentModel.recorded_at.desc(), PaymentModel.id.desc()
    ).execution_options(yield_per=500)
    output = io.StringIO(newline="")
    writer = csv.writer(output)

    def encode_row(values: tuple[object, ...]) -> str:
        writer.writerow([_csv_cell(value) for value in values])
        line = output.getvalue()
        output.seek(0)
        output.truncate(0)
        return line

    rows = await session.stream(statement)
    try:
        yield "\ufeff" + encode_row(
            (
                "ID",
                "Fecha",
                "Tipo",
                "Método",
                "Importe PEN",
                "Importe neto PEN",
                "Pedido",
                "Mesa",
                "Cuenta",
                "Turno",
                "Cajero",
                "N.º de operación",
                "Estado",
            )
        )
        async for payment, cashier, table, void_reason, *_ in rows:
            yield encode_row(
                (
                    payment.id,
                    payment.recorded_at.isoformat(),
                    payment.kind,
                    payment.method_code,
                    payment.amount,
                    payment.amount if void_reason is None else 0,
                    payment.order_id,
                    table,
                    payment.table_account_id,
                    payment.cash_shift_id,
                    cashier,
                    payment.reference_code,
                    "Anulado" if void_reason is not None else "Registrado",
                )
            )
    finally:
        await rows.close()


@payments_router.get("/export", response_class=StreamingResponse)
async def export_payment_history(
    actor: Cashier,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="request")],
    query: Annotated[PaymentHistoryQuery, Query()],
) -> StreamingResponse:
    statement = _payment_history(query)
    return StreamingResponse(
        _payment_report_csv(session, statement),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="reporte-de-cobros.csv"',
            "Cache-Control": "no-store",
        },
    )


@payments_router.get("", response_model=list[PaymentRecordResponse])
async def list_all_payments(
    actor: Cashier,
    session: DatabaseSession,
    query: Annotated[PaymentHistoryQuery, Query()],
) -> list[PaymentRecordResponse]:
    statement = (
        _payment_history(query)
        .order_by(PaymentModel.recorded_at.desc(), PaymentModel.id.desc())
        .limit(query.limit)
        .offset(query.offset)
    )
    models = (await session.execute(statement)).all()
    return [
        PaymentRecordResponse(
            id=str(m.id),
            order_id=str(m.order_id) if m.order_id is not None else None,
            table_account_id=(str(m.table_account_id) if m.table_account_id is not None else None),
            kind=m.kind,
            amount=float(m.amount),
            method_code=m.method_code,
            reference_code=m.reference_code,
            recorded_by_user_id=str(m.recorded_by_user_id),
            recorded_at=m.recorded_at.isoformat(),
            cashier_name=cashier_name,
            table_code=table_code,
            cash_shift_id=m.cash_shift_id,
            is_void=void_reason is not None,
            void_reason=void_reason,
            can_void=(
                actor.is_super_admin
                and m.kind == "COLLECTION"
                and void_reason is None
                and m.cash_shift_id is not None
                and shift_closed is None
                and (order_status == "CONFIRMED" or account_status == "OPEN")
            ),
        )
        for m, cashier_name, table_code, void_reason, shift_closed, order_status, account_status in models
    ]


@collection_router.post(
    "/{order_id}/payments",
    response_model=PaymentSummaryResponse,
    status_code=200,
)
async def record_payment(
    order_id: UUID,
    body: RecordCollectionRequest,
    request_key: RequestKey,
    actor: Cashier,
    session: DatabaseSession,
) -> PaymentSummaryResponse:
    """Register a partial or complete collection for a confirmed order."""
    summary = await record_collection_handler(session)(
        actor=actor,
        order_id=order_id,
        amount=body.amount,
        method_code=body.method_code,
        reference_code=body.reference_code,
        request_key=request_key,
    )
    await realtime_hub.notify_order_event_from_db(
        session,
        "payment.updated",
        order_id=order_id,
        extra={"kind": "COLLECTION"},
    )
    return PaymentSummaryResponse.from_domain(summary)


@collection_router.get(
    "/{order_id}/payments",
    response_model=PaymentSummaryResponse,
)
async def get_payment_summary(
    order_id: UUID,
    actor: CurrentPrincipal,
    session: DatabaseSession,
) -> PaymentSummaryResponse:
    """Query the payment history and balance for an order."""
    summary = await get_payment_summary_handler(session)(actor=actor, order_id=order_id)
    return PaymentSummaryResponse.from_domain(summary)


@table_accounts_router.get("/staff/overview", response_model=list[StaffTableOverviewResponse])
async def list_staff_table_overviews(
    actor: CurrentPrincipal, session: DatabaseSession, response: Response
) -> list[StaffTableOverviewResponse]:
    overviews = await ListTableOverviews(SqlAlchemyTableOverviewReader(session))(actor=actor)
    response.headers["Cache-Control"] = "private, no-store"
    return [StaffTableOverviewResponse.model_validate(table) for table in overviews]


@table_accounts_router.get(
    "/{table_id}/account",
    response_model=TableAccountSummaryResponse,
)
async def get_table_account(
    table_id: UUID,
    actor: CurrentPrincipal,
    session: DatabaseSession,
) -> TableAccountSummaryResponse:
    summary = await get_table_account_handler(session)(actor=actor, table_id=table_id)
    return TableAccountSummaryResponse.from_domain(summary)


@table_accounts_router.post(
    "/{table_id}/account/payments",
    response_model=TableAccountSummaryResponse,
)
async def record_table_account_payment(
    table_id: UUID,
    body: RecordCollectionRequest,
    request_key: RequestKey,
    actor: Cashier,
    session: DatabaseSession,
) -> TableAccountSummaryResponse:
    summary = await record_table_account_payment_handler(session)(
        actor=actor,
        table_id=table_id,
        amount=body.amount,
        method_code=body.method_code,
        reference_code=body.reference_code,
        request_key=request_key,
    )
    return TableAccountSummaryResponse.from_domain(summary)


@table_accounts_router.post(
    "/{table_id}/account/checkout", response_model=TableAccountSummaryResponse
)
async def checkout_table_account(
    table_id: UUID,
    body: TableCheckoutRequest,
    request_key: RequestKey,
    actor: Cashier,
    session: DatabaseSession,
) -> TableAccountSummaryResponse:
    quantities = {item.item_id: item.quantity for item in body.items}
    if len(quantities) != len(body.items):
        raise InvalidPaymentRequestError("Cada producto debe aparecer una sola vez por línea")
    result = await RecordTableCheckout(SqlAlchemyTableAccountRepository(session))(
        actor=actor,
        table_id=table_id,
        account_id=body.account_id,
        key=request_key,
        legs=tuple((p.amount, p.method_code, p.reference_code) for p in body.payments),
        items=quantities,
    )
    return TableAccountSummaryResponse.from_domain(result)


@table_accounts_router.get(
    "/{table_id}/account/checkout-status", response_model=TableAccountSummaryResponse | None
)
async def recover_table_checkout(
    table_id: UUID,
    request_key: Annotated[str, Query(min_length=1, max_length=128)],
    actor: Cashier,
    session: DatabaseSession,
) -> TableAccountSummaryResponse | None:
    result = await RecordTableCheckout(SqlAlchemyTableAccountRepository(session)).recover(
        actor=actor,
        table_id=table_id,
        key=request_key,
    )
    return TableAccountSummaryResponse.from_domain(result) if result is not None else None


class TransferTableRequest(BaseModel):
    target_table_id: UUID


@table_accounts_router.post("/{table_id}/transfer", response_model=TableAccountSummaryResponse)
async def transfer_table_account(
    table_id: UUID,
    body: TransferTableRequest,
    actor: Cashier,
    session: DatabaseSession,
) -> TableAccountSummaryResponse:
    """Move an open table account and all its active orders to an available destination table."""
    if table_id == body.target_table_id:
        raise InvalidPaymentRequestError("Selecciona una mesa destino diferente.")

    ordered_ids = sorted([table_id, body.target_table_id])
    locked_tables = {
        table.id: table
        for table in (
            await session.scalars(
                select(RestaurantTableModel)
                .where(RestaurantTableModel.id.in_(ordered_ids))
                .with_for_update()
            )
        ).all()
    }
    source = locked_tables.get(table_id)
    target = locked_tables.get(body.target_table_id)
    if source is None or target is None:
        raise HTTPException(status_code=404, detail="Mesa de origen o destino no encontrada.")

    source_account = (
        await session.scalars(
            select(TableAccountModel)
            .where(
                TableAccountModel.table_id == table_id,
                TableAccountModel.status == "OPEN",
            )
            .with_for_update()
        )
    ).one_or_none()
    if source_account is None:
        raise HTTPException(
            status_code=409,
            detail="La mesa de origen no tiene una cuenta abierta para transferir.",
        )

    target_open = (
        await session.scalars(
            select(TableAccountModel).where(
                TableAccountModel.table_id == body.target_table_id,
                TableAccountModel.status == "OPEN",
            )
        )
    ).one_or_none()
    if target.is_occupied or target_open is not None:
        raise HTTPException(
            status_code=409,
            detail=f"La mesa destino {target.code} ya se encuentra ocupada.",
        )

    now = datetime.now(ZoneInfo("UTC"))
    source_account.table_id = target.id
    orders = (
        await session.scalars(
            select(OrderModel).where(OrderModel.table_account_id == source_account.id)
        )
    ).all()
    for order in orders:
        order.table_id = target.id
        order.version += 1

    target.is_occupied = True
    target.occupancy_started_at = source.occupancy_started_at or now
    target.updated_at = now
    target.updated_by_user_id = actor.user_id

    source.is_occupied = False
    source.occupancy_started_at = None
    source.updated_at = now
    source.updated_by_user_id = actor.user_id

    await session.flush()
    for order in orders:
        await realtime_hub.notify_order_event(
            "order.updated",
            order_id=order.id,
            customer_user_id=order.customer_user_id,
            guest_session_id=order.guest_session_id,
            extra={"table_id": str(target.id), "table_code": target.code},
        )
    summary = await get_table_account_handler(session)(actor=actor, table_id=target.id)
    return TableAccountSummaryResponse.from_domain(summary)
