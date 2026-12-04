"""Kitchen HTTP request and response models."""

from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from restaurant_app.modules.m05_kitchen.adapters.outbound.item_service import ItemProgress, Stage
from restaurant_app.modules.m05_kitchen.application.use_cases.manage_tickets import (
    KitchenTicketView,
)
from restaurant_app.modules.m05_kitchen.domain.entities import KitchenStatus


class ReadyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    all_items_prepared: bool


class AdvanceItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    quantity: int = Field(gt=0, le=2_147_483_647)
    stage: Stage


class DeliverItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    quantity: int = Field(gt=0, le=2_147_483_647)


class KitchenLineResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    product_id: UUID
    product_name_snapshot: str
    quantity: int
    notes: str | None = None
    item_id: UUID | None = None
    started: int = 0
    ready: int = 0
    delivered: int = 0


class KitchenTicketResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    order_id: UUID
    modality: str
    status: KitchenStatus
    table_id: UUID | None = None
    table_code: str | None = None
    registered_by_name: str | None = None
    lines: list[KitchenLineResponse]
    created_at: datetime
    started_at: datetime | None
    ready_at: datetime | None
    started_by_user_id: UUID | None
    ready_by_user_id: UUID | None

    @classmethod
    def from_view(cls, view: KitchenTicketView, progress: dict[UUID, ItemProgress]) -> Self:
        ticket = view.ticket
        return cls(
            id=ticket.id,
            order_id=ticket.order_id,
            modality=view.modality,
            status=ticket.status,
            table_id=view.table_id,
            table_code=view.table_code,
            registered_by_name=view.registered_by_name,
            lines=[
                KitchenLineResponse(
                    product_id=line.product_id,
                    product_name_snapshot=line.product_name_snapshot,
                    quantity=line.quantity,
                    notes=line.notes,
                    item_id=line.item_id,
                    started=line.quantity
                    if ticket.status is KitchenStatus.READY
                    else counts.started,
                    ready=line.quantity if ticket.status is KitchenStatus.READY else counts.ready,
                    delivered=counts.delivered,
                )
                for line in view.lines
                if line.requires_kitchen
                for counts in [
                    progress.get(line.item_id, ItemProgress()) if line.item_id else ItemProgress()
                ]
            ],
            created_at=ticket.created_at,
            started_at=ticket.started_at,
            ready_at=ticket.ready_at,
            started_by_user_id=ticket.started_by_user_id,
            ready_by_user_id=ticket.ready_by_user_id,
        )
