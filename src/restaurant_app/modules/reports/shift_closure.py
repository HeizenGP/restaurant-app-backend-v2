"""Read-only reconciliation and item attribution for an individual register shift."""

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.modules.m01_access.adapters.inbound.http.dependencies import CurrentPrincipal
from restaurant_app.modules.m01_access.adapters.outbound.models import UserModel
from restaurant_app.modules.m01_access.public import RoleCode
from restaurant_app.modules.m02_catalog_stock.adapters.outbound.models import (
    ProductModel,
    StockMovementModel,
)
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderItemModel, OrderModel
from restaurant_app.modules.m06_payments.adapters.inbound.http.cash_routes import (
    CashShiftResponse,
    summarize_cash_shifts,
)
from restaurant_app.modules.m06_payments.adapters.outbound.models import (
    CashShiftModel,
    PaymentModel,
    TablePaymentAllocation,
)
from restaurant_app.modules.m06_payments.adapters.outbound.valid_payments import active_payment
from restaurant_app.modules.reports.routes import router

ZERO = Decimal("0.00")


class ReportShift(BaseModel):
    id: UUID
    opened_at: datetime
    closed_at: datetime | None
    opened_by: str


class ShiftProduct(BaseModel):
    product_id: UUID
    name: str
    units: int = 0
    sales_value: Decimal = ZERO
    opening_stock: int
    order_debits: int
    adjustments: int
    closing_stock: int


class ShiftClosureReport(BaseModel):
    shift: CashShiftResponse
    as_of: datetime
    collection_total: Decimal
    payment_counts: dict[str, int]
    products: list[ShiftProduct]


def _authorize(actor: CurrentPrincipal) -> None:
    if not set(actor.roles) & {RoleCode.ADMIN, RoleCode.CASHIER, RoleCode.SUPER_ADMIN}:
        raise HTTPException(403, "Se requiere acceso a Caja o Reportes")


@router.get("/shift-closures")
async def list_report_shifts(
    actor: CurrentPrincipal,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 26,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ReportShift]:
    _authorize(actor)
    rows = await session.execute(
        select(
            CashShiftModel.id,
            CashShiftModel.opened_at,
            CashShiftModel.closed_at,
            UserModel.display_name,
        )
        .join(UserModel, UserModel.id == CashShiftModel.opened_by_id)
        .order_by(
            CashShiftModel.closed_at.is_not(None),
            CashShiftModel.opened_at.desc(),
            CashShiftModel.id,
        )
        .limit(limit)
        .offset(offset)
    )
    return [
        ReportShift(id=shift_id, opened_at=opened, closed_at=closed, opened_by=name)
        for shift_id, opened, closed, name in rows
    ]


async def _sold_items(
    session: AsyncSession, shift_id: UUID, end: datetime
) -> list[tuple[UUID, str, int, Decimal]]:
    payment = PaymentModel
    line = OrderItemModel
    allocation = TablePaymentAllocation
    scoped = select(payment).where(payment.cash_shift_id == shift_id, active_payment())
    explicit = (
        scoped.with_only_columns(payment.allocation_request_id)
        .where(payment.kind == "COLLECTION", payment.allocation_request_id.is_not(None))
        .distinct()
    )
    rows = await session.execute(
        select(
            line.product_id,
            line.product_name_snapshot,
            allocation.quantity,
            line.unit_price_snapshot,
        )
        .select_from(allocation)
        .join(line, line.id == allocation.item_id)
        .where(allocation.request_id.in_(explicit))
    )
    sold = [(product, name, quantity, price) for product, name, quantity, price in rows]

    # A balance-only payment has no reliable units until its order or account is settled.
    unallocated = (
        await session.scalars(
            scoped.where(payment.kind == "COLLECTION", payment.allocation_request_id.is_(None))
        )
    ).all()
    orders = {item.order_id for item in unallocated if item.order_id is not None}
    accounts = {item.table_account_id for item in unallocated if item.table_account_id is not None}
    if not orders and not accounts:
        return sold

    line_rows = await session.execute(
        select(OrderModel.id, OrderModel.table_account_id, line)
        .join(line, line.order_id == OrderModel.id)
        .where(
            OrderModel.status.in_(["CONFIRMED", "CLOSED"]),
            OrderModel.created_at <= end,
            or_(OrderModel.id.in_(orders), OrderModel.table_account_id.in_(accounts)),
        )
    )
    lines_by_target = defaultdict(list)
    order_account = {}
    order_values: dict[UUID, Decimal] = defaultdict(lambda: ZERO)
    for order_id, account_id, item in line_rows:
        order_values[order_id] += item.quantity * item.unit_price_snapshot
        if order_id in orders:
            lines_by_target[(order_id, None)].append(item)
        if account_id in accounts:
            order_account[order_id] = account_id
            lines_by_target[(None, account_id)].append(item)

    ledger = await session.scalars(
        select(payment)
        .where(
            or_(payment.order_id.in_(order_values), payment.table_account_id.in_(accounts)),
            payment.recorded_at <= end,
            active_payment(),
        )
        .order_by(payment.recorded_at, payment.id)
    )
    payments_by_target = defaultdict(list)
    direct_totals: dict[UUID, Decimal] = defaultdict(lambda: ZERO)
    for item in ledger:
        payments_by_target[(item.order_id, item.table_account_id)].append(item)
        if item.order_id is not None:
            direct_totals[item.order_id] += item.amount
            if item.order_id in order_account:
                payments_by_target[(None, order_account[item.order_id])].append(item)

    for target, items in lines_by_target.items():
        payments = payments_by_target[target]
        total = sum((item.quantity * item.unit_price_snapshot for item in items), ZERO)
        if not payments or sum((item.amount for item in payments), ZERO) < total:
            continue
        last = payments[-1]
        if (
            last.cash_shift_id != shift_id
            or last.kind != "COLLECTION"
            or last.allocation_request_id is not None
            or (target[0] is None and last.table_account_id is None)
        ):
            continue
        # Exclude units already reported through a checkout selection in any shift.
        requests = {item.allocation_request_id for item in payments if item.allocation_request_id}
        paid_units = {}
        if requests:
            paid_units = dict(
                (
                    await session.execute(
                        select(allocation.item_id, func.sum(allocation.quantity))
                        .where(allocation.request_id.in_(requests))
                        .group_by(allocation.item_id)
                    )
                ).all()
            )
        for item in items:
            if target[0] is None and direct_totals[item.order_id] >= order_values[item.order_id]:
                continue
            quantity = item.quantity - paid_units.get(item.id, 0)
            if quantity > 0:
                sold.append(
                    (
                        item.product_id,
                        item.product_name_snapshot,
                        quantity,
                        item.unit_price_snapshot,
                    )
                )
    return sold


async def _products(
    session: AsyncSession, shift: CashShiftModel, end: datetime
) -> list[ShiftProduct]:
    sold_by_id: dict[UUID, tuple[str, int, Decimal]] = {}
    for product_id, name, units, price in await _sold_items(session, shift.id, end):
        previous = sold_by_id.get(product_id, (name, 0, ZERO))
        sold_by_id[product_id] = (previous[0], previous[1] + units, previous[2] + units * price)

    movement = StockMovementModel
    during = and_(movement.recorded_at >= shift.opened_at, movement.recorded_at <= end)
    movements = (
        select(
            movement.product_id,
            func.count().filter(during).label("in_shift"),
            func.coalesce(
                func.sum(movement.quantity_delta).filter(during, movement.kind == "ORDER"), 0
            ).label("debits"),
            func.coalesce(
                func.sum(movement.quantity_delta).filter(during, movement.kind != "ORDER"), 0
            ).label("adjustments"),
            func.coalesce(
                func.sum(movement.quantity_delta).filter(movement.recorded_at > end), 0
            ).label("later"),
        )
        .where(movement.recorded_at >= shift.opened_at)
        .group_by(movement.product_id)
        .subquery()
    )
    rows = await session.execute(
        select(
            ProductModel.id,
            ProductModel.name,
            ProductModel.stock_qty,
            movements.c.debits,
            movements.c.adjustments,
            movements.c.later,
        )
        .outerjoin(movements, movements.c.product_id == ProductModel.id)
        .where(or_(movements.c.in_shift > 0, ProductModel.id.in_(sold_by_id)))
        .order_by(func.lower(ProductModel.name), ProductModel.id)
    )
    products = []
    for product_id, name, current, debit, adjustment, later in rows:
        name, units, value = sold_by_id.get(product_id, (name, 0, ZERO))
        closing = current - (later or 0)
        products.append(
            ShiftProduct(
                product_id=product_id,
                name=name,
                units=units,
                sales_value=value,
                opening_stock=closing - (debit or 0) - (adjustment or 0),
                order_debits=-(debit or 0),
                adjustments=adjustment or 0,
                closing_stock=closing,
            )
        )
    return products


@router.get("/shift-closures/{shift_id}")
async def get_shift_closure(
    shift_id: UUID, actor: CurrentPrincipal, session: DatabaseSession
) -> ShiftClosureReport:
    _authorize(actor)
    shift = await session.get(CashShiftModel, shift_id)
    if shift is None:
        raise HTTPException(404, "No se encontró el turno")
    if shift.closed_at is None:
        # Current cash writes and closing hold the exclusive register lock.
        await session.execute(text("SELECT pg_advisory_xact_lock_shared(606, 1)"))
        await session.refresh(shift)
    end = shift.closed_at or datetime.now(UTC)
    summary = (await summarize_cash_shifts(session, [shift]))[0]
    methods = await session.execute(
        select(PaymentModel.method_code, func.count())
        .where(PaymentModel.cash_shift_id == shift.id, active_payment())
        .group_by(PaymentModel.method_code)
    )
    return ShiftClosureReport(
        shift=summary,
        as_of=end,
        collection_total=sum(summary.totals.values(), ZERO),
        payment_counts={method: count for method, count in methods if method is not None},
        products=await _products(session, shift, end),
    )
