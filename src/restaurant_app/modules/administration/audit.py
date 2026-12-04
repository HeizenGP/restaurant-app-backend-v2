"""Admin-only audit queries, summaries, and minimal access-event writes."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import Select, case, func, or_, select

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.modules.administration.audit_store import AuditEvent
from restaurant_app.modules.m01_access.adapters.inbound.http.dependencies import AdminPrincipal
from restaurant_app.modules.m01_access.adapters.outbound.models import UserModel

router = APIRouter(prefix="/audit", tags=["Audit"])


class AuditEventResponse(BaseModel):
    id: int
    recorded_at: datetime
    actor_id: UUID | None
    actor: str | None
    resource: str
    resource_id: str | None
    action: str
    outcome: str
    before: dict | None
    after: dict | None


class AuditSummaryResponse(BaseModel):
    total: int
    success_count: int
    rejected_count: int
    unique_actors: int
    latest_recorded_at: datetime | None


def _apply_audit_filters(
    statement: Select,
    *,
    view: Literal["activity", "access"],
    resource: str | None = None,
    action: str | None = None,
    outcome: Literal["SUCCESS", "REJECTED"] | None = None,
    actor_id: UUID | None = None,
    q: str | None = None,
    recorded_from: AwareDatetime | None = None,
    recorded_before: AwareDatetime | None = None,
) -> Select:
    if (
        recorded_from is not None
        and recorded_before is not None
        and recorded_from >= recorded_before
    ):
        raise HTTPException(
            status_code=422, detail="El rango de fechas de auditoría no es válido."
        )

    statement = statement.where(
        AuditEvent.resource == "access" if view == "access" else AuditEvent.resource != "access"
    )
    if resource is not None and resource.strip():
        statement = statement.where(AuditEvent.resource == resource.strip())
    if action is not None and action.strip():
        statement = statement.where(AuditEvent.action == action.strip())
    if outcome is not None:
        statement = statement.where(AuditEvent.outcome == outcome)
    if actor_id is not None:
        statement = statement.where(AuditEvent.actor_id == actor_id)
    if recorded_from is not None:
        statement = statement.where(AuditEvent.recorded_at >= recorded_from)
    if recorded_before is not None:
        statement = statement.where(AuditEvent.recorded_at < recorded_before)
    if q is not None and q.strip():
        pattern = f"%{q.strip()}%"
        statement = statement.where(
            or_(
                UserModel.display_name.ilike(pattern),
                AuditEvent.resource_id.ilike(pattern),
                AuditEvent.action.ilike(pattern),
                AuditEvent.resource.ilike(pattern),
            )
        )
    return statement


@router.get("/{view}/summary", response_model=AuditSummaryResponse)
async def get_audit_summary(
    view: Literal["activity", "access"],
    actor: AdminPrincipal,
    session: DatabaseSession,
    resource: Annotated[str | None, Query(max_length=32)] = None,
    action: Annotated[str | None, Query(max_length=32)] = None,
    outcome: Literal["SUCCESS", "REJECTED"] | None = None,
    actor_id: UUID | None = None,
    q: Annotated[str | None, Query(max_length=80)] = None,
    recorded_from: AwareDatetime | None = None,
    recorded_before: AwareDatetime | None = None,
) -> AuditSummaryResponse:
    statement = select(
        func.count(AuditEvent.id),
        func.coalesce(func.sum(case((AuditEvent.outcome == "SUCCESS", 1), else_=0)), 0),
        func.coalesce(func.sum(case((AuditEvent.outcome == "REJECTED", 1), else_=0)), 0),
        func.count(func.distinct(AuditEvent.actor_id)),
        func.max(AuditEvent.recorded_at),
    ).outerjoin(UserModel, UserModel.id == AuditEvent.actor_id)
    statement = _apply_audit_filters(
        statement,
        view=view,
        resource=resource,
        action=action,
        outcome=outcome,
        actor_id=actor_id,
        q=q,
        recorded_from=recorded_from,
        recorded_before=recorded_before,
    )
    row = (await session.execute(statement)).one()
    return AuditSummaryResponse(
        total=int(row[0] or 0),
        success_count=int(row[1] or 0),
        rejected_count=int(row[2] or 0),
        unique_actors=int(row[3] or 0),
        latest_recorded_at=row[4],
    )


@router.get("/{view}", response_model=list[AuditEventResponse])
async def list_audit_events(
    view: Literal["activity", "access"],
    actor: AdminPrincipal,
    session: DatabaseSession,
    before_id: Annotated[int | None, Query(ge=1)] = None,
    resource: Annotated[str | None, Query(max_length=32)] = None,
    action: Annotated[str | None, Query(max_length=32)] = None,
    outcome: Literal["SUCCESS", "REJECTED"] | None = None,
    actor_id: UUID | None = None,
    q: Annotated[str | None, Query(max_length=80)] = None,
    recorded_from: AwareDatetime | None = None,
    recorded_before: AwareDatetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
) -> list[AuditEventResponse]:
    statement = select(AuditEvent, UserModel.display_name).outerjoin(
        UserModel, UserModel.id == AuditEvent.actor_id
    )
    statement = _apply_audit_filters(
        statement,
        view=view,
        resource=resource,
        action=action,
        outcome=outcome,
        actor_id=actor_id,
        q=q,
        recorded_from=recorded_from,
        recorded_before=recorded_before,
    )
    if before_id is not None:
        statement = statement.where(AuditEvent.id < before_id)
    rows = await session.execute(statement.order_by(AuditEvent.id.desc()).limit(limit))
    return [
        AuditEventResponse(
            id=entry.id,
            recorded_at=entry.recorded_at,
            actor_id=entry.actor_id,
            actor=name,
            resource=entry.resource,
            resource_id=entry.resource_id,
            action=entry.action,
            outcome=entry.outcome,
            before=entry.before,
            after=entry.after,
        )
        for entry, name in rows
    ]
