"""SQLAlchemy Async persistence for the approved restaurant_tables table."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from restaurant_app.modules.m03_tables.adapters.outbound.models import (
    RestaurantTableModel,
    TableAccountModel,
)
from restaurant_app.modules.m03_tables.domain.entities import RestaurantTable
from restaurant_app.modules.m03_tables.domain.errors import (
    TableAccountConflictError,
    TableCodeConflictError,
    TableNotFoundError,
    TableOccupancyConflictError,
)
from restaurant_app.modules.m04_orders.adapters.outbound.models import OrderModel
from restaurant_app.modules.m06_payments.adapters.outbound.models import PaymentModel
from restaurant_app.modules.m06_payments.adapters.outbound.valid_payments import active_payment


class SqlAlchemyTableRepository:
    """Use the request-owned transaction; lock rows for occupancy changes."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _table(model: RestaurantTableModel) -> RestaurantTable:
        return RestaurantTable(
            id=model.id,
            code=model.code,
            area_label=model.area_label,
            is_occupied=model.is_occupied,
            updated_at=model.updated_at,
            updated_by_user_id=model.updated_by_user_id,
            occupancy_started_at=model.occupancy_started_at,
        )

    async def list_tables(self) -> list[RestaurantTable]:
        statement = select(RestaurantTableModel).order_by(
            RestaurantTableModel.area_label, RestaurantTableModel.code
        )
        return [self._table(row) for row in (await self._session.scalars(statement)).all()]

    async def get_table(
        self, table_id: UUID, *, lock: bool = False, write: bool = False
    ) -> RestaurantTable | None:
        if lock:
            model = (
                await self._session.scalars(
                    select(RestaurantTableModel)
                    .where(RestaurantTableModel.id == table_id)
                    .with_for_update(read=not write)
                )
            ).one_or_none()
        else:
            model = await self._session.get(RestaurantTableModel, table_id)
        return None if model is None else self._table(model)

    async def create_table(
        self, *, code: str, area_label: str | None, actor_id: UUID
    ) -> RestaurantTable:
        model = RestaurantTableModel(code=code, area_label=area_label, updated_by_user_id=actor_id)
        self._session.add(model)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise TableCodeConflictError from error
        await self._session.refresh(model)
        return self._table(model)

    async def update_table(
        self,
        table_id: UUID,
        *,
        code: str | None,
        area_label: str | None,
        change_area_label: bool,
        actor_id: UUID,
    ) -> RestaurantTable:
        statement = (
            select(RestaurantTableModel)
            .where(RestaurantTableModel.id == table_id)
            .with_for_update()
        )
        model = (await self._session.scalars(statement)).one_or_none()
        if model is None:
            raise TableNotFoundError
        changed = False
        if code is not None and model.code != code:
            model.code = code
            changed = True
        if change_area_label and model.area_label != area_label:
            model.area_label = area_label
            changed = True
        if changed:
            model.updated_at = func.clock_timestamp()
            model.updated_by_user_id = actor_id
            try:
                await self._session.flush()
            except IntegrityError as error:
                raise TableCodeConflictError from error
            await self._session.refresh(model)
        return self._table(model)

    async def set_occupancy(
        self, table_id: UUID, *, is_occupied: bool, actor_id: UUID | None = None
    ) -> RestaurantTable:
        statement = (
            select(RestaurantTableModel)
            .where(RestaurantTableModel.id == table_id)
            .with_for_update()
        )
        model = (await self._session.scalars(statement)).one_or_none()
        if model is None:
            raise TableNotFoundError
        if model.is_occupied != is_occupied:
            if not is_occupied:
                open_accounts = list(
                    (
                        await self._session.scalars(
                            select(TableAccountModel)
                            .where(
                                TableAccountModel.table_id == table_id,
                                TableAccountModel.status == "OPEN",
                            )
                            .with_for_update()
                        )
                    ).all()
                )
                for open_account in open_accounts:
                    account_total = await self._session.scalar(
                        select(
                            func.coalesce(func.sum(OrderModel.total_amount), Decimal("0"))
                        ).where(
                            OrderModel.table_account_id == open_account.id,
                            OrderModel.status.notin_(["REJECTED", "CANCELLED"]),
                        )
                    )
                    account_paid = await self._session.scalar(
                        select(func.coalesce(func.sum(PaymentModel.amount), Decimal("0")))
                        .select_from(PaymentModel)
                        .outerjoin(OrderModel, OrderModel.id == PaymentModel.order_id)
                        .where(
                            active_payment(),
                            (PaymentModel.table_account_id == open_account.id)
                            | (OrderModel.table_account_id == open_account.id),
                        )
                    )
                    total = Decimal(str(account_total or 0))
                    paid = Decimal(str(account_paid or 0))
                    if paid < total:
                        balance = total - paid
                        raise TableOccupancyConflictError(
                            f"No se puede liberar la mesa: su cuenta abierta tiene un saldo pendiente de S/ {balance:.2f}."
                        )
                    now = func.clock_timestamp()
                    await self._session.execute(
                        update(OrderModel)
                        .where(
                            OrderModel.table_account_id == open_account.id,
                            OrderModel.status.in_(["REQUESTED", "APPROVED", "CONFIRMED"]),
                        )
                        .values(
                            status="CLOSED",
                            closed_at=now,
                            closed_by_user_id=actor_id,
                        )
                    )
                    open_account.status = "PAID"
                    open_account.closed_at = now
                    open_account.closed_by_user_id = actor_id
                await self._session.flush()
                active_orders_stmt = (
                    select(
                        OrderModel.id,
                        OrderModel.total_amount,
                        func.coalesce(
                            func.sum(PaymentModel.amount).filter(active_payment()), Decimal("0")
                        ).label("paid"),
                    )
                    .outerjoin(PaymentModel, PaymentModel.order_id == OrderModel.id)
                    .where(
                        OrderModel.table_id == table_id,
                        OrderModel.status.in_(["REQUESTED", "APPROVED", "CONFIRMED"]),
                    )
                    .group_by(OrderModel.id, OrderModel.total_amount)
                )
                rows = (await self._session.execute(active_orders_stmt)).all()
                for row in rows:
                    ord_id, ord_total, ord_paid = row[0], row[1], row[2]
                    balance = ord_total - ord_paid
                    if balance > Decimal("0.00"):
                        raise TableOccupancyConflictError(
                            f"No se puede liberar la mesa: la orden #{str(ord_id)[:8].upper()} tiene un saldo pendiente de S/ {balance:.2f} por cobrar."
                        )

                await self._session.execute(
                    update(OrderModel)
                    .where(
                        OrderModel.table_id == table_id,
                        OrderModel.status.in_(["REQUESTED", "APPROVED", "CONFIRMED"]),
                    )
                    .values(status="CLOSED")
                )

            model.is_occupied = is_occupied
            model.occupancy_started_at = func.clock_timestamp() if is_occupied else None
            model.updated_at = func.clock_timestamp()
            model.updated_by_user_id = actor_id
            await self._session.flush()
            await self._session.refresh(model)
        return self._table(model)

    async def get_or_create_open_account(
        self,
        table_id: UUID,
        *,
        customer_user_id: UUID | None,
        guest_session_id: UUID | None,
        opened_by_user_id: UUID | None,
        join_as_staff: bool = False,
    ) -> UUID:
        """Return the account for the locked visit without changing its owner."""
        account = (
            await self._session.scalars(
                select(TableAccountModel)
                .where(
                    TableAccountModel.table_id == table_id,
                    TableAccountModel.status == "OPEN",
                )
                .with_for_update()
            )
        ).one_or_none()
        if account is not None:
            if not join_as_staff and (
                account.customer_user_id != customer_user_id
                or account.guest_session_id != guest_session_id
            ):
                raise TableAccountConflictError(
                    "The open table account belongs to another service session"
                )
            return account.id

        account = TableAccountModel(
            table_id=table_id,
            customer_user_id=customer_user_id,
            guest_session_id=guest_session_id,
            opened_by_user_id=opened_by_user_id,
        )
        self._session.add(account)
        await self._session.flush()
        return account.id
