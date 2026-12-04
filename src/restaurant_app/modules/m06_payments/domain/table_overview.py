"""Financial and kitchen figures for the staff tables screen."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Self
from uuid import UUID

ZERO = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class TableKitchenProduct:
    name: str
    quantity: int


@dataclass(frozen=True, slots=True)
class TableKitchenOrder:
    id: UUID
    stage: str
    products: tuple[TableKitchenProduct, ...]


@dataclass(frozen=True, slots=True)
class TableOverviewOrder:
    total: Decimal
    can_charge: bool
    allocated_amount: Decimal
    unallocated_amount: Decimal
    kitchen_order: TableKitchenOrder | None


@dataclass(frozen=True, slots=True)
class TableOverviewFigures:
    balance: Decimal
    ready_to_charge: Decimal
    kitchen_orders: tuple[TableKitchenOrder, ...]

    @classmethod
    def calculate(cls, orders: list[TableOverviewOrder], paid_amount: Decimal) -> Self:
        balance = max(ZERO, sum((order.total for order in orders), ZERO) - paid_amount)
        ready_to_charge = ZERO
        if orders and all(order.can_charge for order in orders):
            ready_to_charge = balance
        elif sum((order.allocated_amount for order in orders), ZERO) == paid_amount:
            ready_to_charge = min(
                balance,
                sum((order.unallocated_amount for order in orders if order.can_charge), ZERO),
            )
        return cls(
            balance=balance,
            ready_to_charge=ready_to_charge,
            kitchen_orders=tuple(
                order.kitchen_order for order in orders if order.kitchen_order is not None
            ),
        )


@dataclass(frozen=True, slots=True)
class StaffTableOverview:
    id: UUID
    code: str
    area_label: str | None
    is_occupied: bool
    occupancy_started_at: datetime | None
    updated_at: datetime
    overview: TableOverviewFigures
