"""Strict M04 request and immutable snapshot REST contracts."""

from datetime import datetime
from decimal import Decimal
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from restaurant_app.modules.m04_orders.domain.entities import (
    Channel,
    Modality,
    Order,
    OrderLine,
    RequestedItem,
)


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ItemRequest(StrictRequest):
    product_id: UUID
    quantity: int = Field(gt=0, le=2_147_483_647)
    notes: str | None = Field(default=None, max_length=240)

    def to_domain(self) -> RequestedItem:
        clean_notes = self.notes.strip() if self.notes else None
        return RequestedItem(
            product_id=self.product_id,
            quantity=self.quantity,
            notes=clean_notes or None,
        )


class OrderCreateRequest(StrictRequest):
    modality: Modality
    items: list[ItemRequest] = Field(min_length=1, max_length=100)
    table_id: UUID | None = None
    delivery_address: str | None = Field(default=None, min_length=1, max_length=1000)
    contact_name: str | None = Field(default=None, min_length=1, max_length=120)
    contact_phone: str | None = Field(default=None, min_length=1, max_length=30)
    preferred_payment_method: str | None = Field(default=None, min_length=1, max_length=16)


class ManualOrderCreateRequest(OrderCreateRequest):
    channel: Literal[Channel.PHONE, Channel.WHATSAPP]


class WaiterOrderCreateRequest(StrictRequest):
    table_id: UUID
    items: list[ItemRequest] = Field(min_length=1, max_length=100)


class DecisionRequest(StrictRequest):
    approved: bool
    table_verified: bool = False


class ConfirmOrderRequest(StrictRequest):
    skip_advance: bool = False


class OrderLineResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    product_id: UUID
    product_name_snapshot: str
    quantity: int
    unit_price_snapshot: Decimal
    notes: str | None = None

    @classmethod
    def from_domain(cls, line: OrderLine) -> Self:
        return cls(
            product_id=line.product_id,
            product_name_snapshot=line.product_name_snapshot,
            quantity=line.quantity,
            unit_price_snapshot=line.unit_price_snapshot,
            notes=line.notes,
        )


class OrderActorResponse(BaseModel):
    user_id: UUID
    display_name: str | None


class OrderResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    modality: Modality
    channel: Channel
    status: str
    table_id: UUID | None
    table_code: str | None = None
    table_account_id: UUID | None
    delivery_address: str | None
    contact_name: str | None
    contact_phone: str | None
    preferred_payment_method: str | None = None
    total_amount: Decimal
    lines: list[OrderLineResponse]
    created_at: datetime
    decided_at: datetime | None
    table_verified_at: datetime | None
    registered_by: OrderActorResponse | None = None
    decided_by: OrderActorResponse | None = None
    confirmed_by: OrderActorResponse | None = None
    confirmed_at: datetime | None = None

    @classmethod
    def from_domain(cls, order: Order, *, actor_names: dict[UUID, str] | None = None) -> Self:
        def actor_response(user_id: UUID | None) -> OrderActorResponse | None:
            if user_id is None or actor_names is None:
                return None
            return OrderActorResponse(user_id=user_id, display_name=actor_names.get(user_id))

        return cls(
            id=order.id,
            modality=order.modality,
            channel=order.channel,
            status=order.status,
            table_id=order.table_id,
            table_code=order.table_code,
            table_account_id=order.table_account_id,
            delivery_address=order.delivery_address,
            contact_name=order.contact_name,
            contact_phone=order.contact_phone,
            preferred_payment_method=order.preferred_payment_method,
            total_amount=order.total_amount,
            lines=[OrderLineResponse.from_domain(line) for line in order.lines],
            created_at=order.created_at,
            decided_at=order.decided_at,
            table_verified_at=order.table_verified_at,
            registered_by=actor_response(order.registered_by_user_id),
            decided_by=actor_response(order.decided_by_user_id),
            confirmed_by=actor_response(order.confirmed_by_user_id),
            confirmed_at=order.confirmed_at if actor_names is not None else None,
        )
