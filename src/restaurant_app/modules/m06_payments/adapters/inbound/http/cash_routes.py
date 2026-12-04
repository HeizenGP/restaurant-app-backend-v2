"""Register operations over M06 collections and persisted shifts."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.modules.m01_access.adapters.outbound.models import UserModel
from restaurant_app.modules.m06_payments.adapters.inbound.http.dependencies import Cashier
from restaurant_app.modules.m06_payments.adapters.outbound.cash_shifts import get_open_shift
from restaurant_app.modules.m06_payments.adapters.outbound.models import (
    CashShiftModel,
    CashShiftMovementModel,
    PaymentModel,
)
from restaurant_app.modules.m06_payments.adapters.outbound.valid_payments import active_payment
from restaurant_app.modules.m06_payments.domain.errors import (
    InvalidPaymentRequestError,
    PaymentConflictError,
)

router = APIRouter(prefix="/cash-shifts", tags=["M06 register"])
Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]


class OpenShiftRequest(BaseModel):
    initial_amount: Money
    notes: str | None = Field(default=None, max_length=500)


class CloseShiftRequest(BaseModel):
    counted_cash: Money
    counted_yape: Money | None = None
    counted_plin: Money | None = None
    counted_card: Money | None = None
    notes: str | None = Field(default=None, max_length=500)


class CashShiftMovementRequest(BaseModel):
    kind: Literal["IN", "OUT"]
    amount: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    reason: str = Field(min_length=1, max_length=240)


class CashShiftMovementResponse(BaseModel):
    id: UUID
    cash_shift_id: UUID
    kind: Literal["IN", "OUT"]
    amount: Decimal
    reason: str
    recorded_by: str
    recorded_at: datetime


class CashShiftResponse(BaseModel):
    id: UUID
    opened_at: datetime
    opened_by: str
    initial_amount: Decimal
    opening_notes: str | None
    closed_at: datetime | None
    closed_by: str | None
    counted_cash: Decimal | None
    counted_by_method: dict[str, Decimal] = Field(default_factory=dict)
    differences_by_method: dict[str, Decimal] = Field(default_factory=dict)
    total_difference: Decimal | None = None
    cash_in: Decimal = Decimal(0)
    cash_out: Decimal = Decimal(0)
    closing_notes: str | None
    totals: dict[str, Decimal]
    expected_cash: Decimal
    difference: Decimal | None


async def summarize_cash_shifts(
    session: DatabaseSession, shifts: list[CashShiftModel]
) -> list[CashShiftResponse]:
    if not shifts:
        return []
    users = {shift.opened_by_id for shift in shifts}
    users.update(shift.closed_by_id for shift in shifts if shift.closed_by_id)
    names = dict(
        (
            await session.execute(
                select(UserModel.id, UserModel.display_name).where(UserModel.id.in_(users))
            )
        ).all()
    )
    totals: dict[UUID, dict[str, Decimal]] = {}
    rows = await session.execute(
        select(PaymentModel.cash_shift_id, PaymentModel.method_code, func.sum(PaymentModel.amount))
        .where(PaymentModel.cash_shift_id.in_([shift.id for shift in shifts]), active_payment())
        .group_by(PaymentModel.cash_shift_id, PaymentModel.method_code)
    )
    for shift_id, method, amount in rows:
        if shift_id is not None and method is not None:
            totals.setdefault(shift_id, {})[method] = amount

    movement_totals: dict[UUID, dict[str, Decimal]] = {}
    movement_rows = await session.execute(
        select(
            CashShiftMovementModel.cash_shift_id,
            CashShiftMovementModel.kind,
            func.sum(CashShiftMovementModel.amount),
        )
        .where(CashShiftMovementModel.cash_shift_id.in_([shift.id for shift in shifts]))
        .group_by(CashShiftMovementModel.cash_shift_id, CashShiftMovementModel.kind)
    )
    for shift_id, kind, amount in movement_rows:
        movement_totals.setdefault(shift_id, {})[kind] = amount

    result = []
    for shift in shifts:
        methods = totals.get(shift.id, {})
        shift_moves = movement_totals.get(shift.id, {})
        cash_in = shift_moves.get("IN", Decimal(0))
        cash_out = shift_moves.get("OUT", Decimal(0))
        # Caja chica se controla aparte: no suma ni descuenta del efectivo esperado de la caja principal.
        expected = shift.initial_amount + methods.get("EFECTIVO", Decimal(0))
        cash_diff = shift.counted_cash - expected if shift.counted_cash is not None else None
        counted_by_method: dict[str, Decimal] = {}
        differences_by_method: dict[str, Decimal] = {}
        if shift.counted_cash is not None:
            counted_by_method["EFECTIVO"] = shift.counted_cash
            assert cash_diff is not None
            differences_by_method["EFECTIVO"] = cash_diff
        for method_code, counted_value in (
            ("YAPE", shift.counted_yape),
            ("PLIN", shift.counted_plin),
            ("TARJETA", shift.counted_card),
        ):
            if counted_value is not None:
                counted_by_method[method_code] = counted_value
                differences_by_method[method_code] = counted_value - methods.get(
                    method_code, Decimal(0)
                )
        total_diff = (
            sum(differences_by_method.values(), Decimal(0)) if differences_by_method else None
        )
        result.append(
            CashShiftResponse(
                id=shift.id,
                opened_at=shift.opened_at,
                opened_by=names[shift.opened_by_id],
                initial_amount=shift.initial_amount,
                opening_notes=shift.opening_notes,
                closed_at=shift.closed_at,
                closed_by=names.get(shift.closed_by_id) if shift.closed_by_id else None,
                counted_cash=shift.counted_cash,
                counted_by_method=counted_by_method,
                differences_by_method=differences_by_method,
                total_difference=total_diff,
                cash_in=cash_in,
                cash_out=cash_out,
                closing_notes=shift.closing_notes,
                totals=methods,
                expected_cash=expected,
                difference=cash_diff,
            )
        )
    return result


@router.get("/current")
async def current_shift(actor: Cashier, session: DatabaseSession) -> CashShiftResponse | None:
    shift = await get_open_shift(session)
    return (await summarize_cash_shifts(session, [shift]))[0] if shift else None


@router.get("")
async def list_shifts(
    actor: Cashier,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[CashShiftResponse]:
    shifts = await session.scalars(
        select(CashShiftModel)
        .where(CashShiftModel.closed_at.is_not(None))
        .order_by(CashShiftModel.opened_at.desc(), CashShiftModel.id)
        .limit(limit)
        .offset(offset)
    )
    return await summarize_cash_shifts(session, list(shifts))


@router.post("", status_code=201)
async def open_shift(
    body: OpenShiftRequest, actor: Cashier, session: DatabaseSession
) -> CashShiftResponse:
    if await get_open_shift(session, lock=True) is not None:
        raise PaymentConflictError("Ya existe un turno de caja abierto")
    assert actor.user_id is not None
    shift = CashShiftModel(
        opened_at=datetime.now(UTC),
        opened_by_id=actor.user_id,
        initial_amount=body.initial_amount,
        opening_notes=body.notes,
    )
    session.add(shift)
    await session.flush()
    return (await summarize_cash_shifts(session, [shift]))[0]


@router.post("/{shift_id}/close")
async def close_shift(
    shift_id: UUID, body: CloseShiftRequest, actor: Cashier, session: DatabaseSession
) -> CashShiftResponse:
    shift = await get_open_shift(session, lock=True)
    if shift is None or shift.id != shift_id:
        raise PaymentConflictError("Ese turno ya no está abierto")
    assert actor.user_id is not None
    shift.closed_at = datetime.now(UTC)
    shift.closed_by_id = actor.user_id
    shift.counted_cash = body.counted_cash
    shift.counted_yape = body.counted_yape
    shift.counted_plin = body.counted_plin
    shift.counted_card = body.counted_card
    shift.closing_notes = body.notes
    await session.flush()
    return (await summarize_cash_shifts(session, [shift]))[0]


class PettyCashHistoryResponse(BaseModel):
    balance: Decimal
    total_in: Decimal
    total_out: Decimal
    items: list[CashShiftMovementResponse]


@router.get("/movements", response_model=PettyCashHistoryResponse)
async def list_petty_cash_history(
    actor: Cashier,
    session: DatabaseSession,
    kind: Literal["IN", "OUT"] | None = None,
    q: Annotated[str | None, Query(max_length=80)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PettyCashHistoryResponse:
    summary_row = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(
                        case(
                            (CashShiftMovementModel.kind == "IN", CashShiftMovementModel.amount),
                            else_=Decimal(0),
                        )
                    ),
                    Decimal(0),
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (CashShiftMovementModel.kind == "OUT", CashShiftMovementModel.amount),
                            else_=Decimal(0),
                        )
                    ),
                    Decimal(0),
                ),
            )
        )
    ).one()
    total_in = Decimal(summary_row[0] or 0)
    total_out = Decimal(summary_row[1] or 0)

    statement = select(CashShiftMovementModel, UserModel.display_name).join(
        UserModel, UserModel.id == CashShiftMovementModel.recorded_by_id
    )
    if kind is not None:
        statement = statement.where(CashShiftMovementModel.kind == kind)
    if q is not None and q.strip():
        pattern = f"%{q.strip()}%"
        statement = statement.where(
            or_(
                CashShiftMovementModel.reason.ilike(pattern),
                UserModel.display_name.ilike(pattern),
            )
        )
    rows = (
        await session.execute(
            statement.order_by(CashShiftMovementModel.recorded_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    items = [
        CashShiftMovementResponse(
            id=move.id,
            cash_shift_id=move.cash_shift_id,
            kind=move.kind,  # type: ignore[arg-type]
            amount=move.amount,
            reason=move.reason,
            recorded_by=display_name,
            recorded_at=move.recorded_at,
        )
        for move, display_name in rows
    ]
    return PettyCashHistoryResponse(
        balance=total_in - total_out,
        total_in=total_in,
        total_out=total_out,
        items=items,
    )


@router.get("/{shift_id}/movements", response_model=list[CashShiftMovementResponse])
async def list_shift_movements(
    shift_id: UUID, actor: Cashier, session: DatabaseSession
) -> list[CashShiftMovementResponse]:
    rows = (
        await session.execute(
            select(CashShiftMovementModel, UserModel.display_name)
            .join(UserModel, UserModel.id == CashShiftMovementModel.recorded_by_id)
            .where(CashShiftMovementModel.cash_shift_id == shift_id)
            .order_by(CashShiftMovementModel.recorded_at.desc())
        )
    ).all()
    return [
        CashShiftMovementResponse(
            id=move.id,
            cash_shift_id=move.cash_shift_id,
            kind=move.kind,  # type: ignore[arg-type]
            amount=move.amount,
            reason=move.reason,
            recorded_by=display_name,
            recorded_at=move.recorded_at,
        )
        for move, display_name in rows
    ]


@router.post("/current/movements", status_code=201, response_model=CashShiftMovementResponse)
async def create_shift_movement(
    body: CashShiftMovementRequest, actor: Cashier, session: DatabaseSession
) -> CashShiftMovementResponse:
    reason = body.reason.strip()
    if not reason:
        raise InvalidPaymentRequestError("Ingresa un motivo para el movimiento de caja")
    shift = await get_open_shift(session, lock=True)
    if shift is None:
        raise PaymentConflictError("Debes abrir un turno de caja antes de registrar movimientos")
    assert actor.user_id is not None
    movement = CashShiftMovementModel(
        cash_shift_id=shift.id,
        kind=body.kind,
        amount=body.amount,
        reason=reason,
        recorded_by_id=actor.user_id,
        recorded_at=datetime.now(UTC),
    )
    session.add(movement)
    await session.flush()
    await session.refresh(movement)
    user_name = (
        await session.scalar(select(UserModel.display_name).where(UserModel.id == actor.user_id))
    ) or "Personal"
    return CashShiftMovementResponse(
        id=movement.id,
        cash_shift_id=movement.cash_shift_id,
        kind=movement.kind,  # type: ignore[arg-type]
        amount=movement.amount,
        reason=movement.reason,
        recorded_by=user_name,
        recorded_at=movement.recorded_at,
    )
