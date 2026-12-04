"""Unit tests for audit filter validation and route registration."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from restaurant_app.main import app
from restaurant_app.modules.administration.audit import _apply_audit_filters
from restaurant_app.modules.administration.audit_store import AuditEvent
from restaurant_app.modules.m01_access.adapters.outbound.models import UserModel


def test_audit_routes_registered_in_openapi() -> None:
    paths = app.openapi()["paths"]
    assert "/api/v1/audit/{view}" in paths
    assert "/api/v1/audit/{view}/summary" in paths


def test_apply_audit_filters_rejects_inverted_date_range() -> None:
    stmt = select(AuditEvent).outerjoin(UserModel, UserModel.id == AuditEvent.actor_id)
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    with pytest.raises(HTTPException) as exc_info:
        _apply_audit_filters(
            stmt,
            view="activity",
            recorded_from=now,
            recorded_before=now,
        )
    assert exc_info.value.status_code == 422


def test_apply_audit_filters_builds_query_for_all_parameters() -> None:
    stmt = select(AuditEvent).outerjoin(UserModel, UserModel.id == AuditEvent.actor_id)
    filtered = _apply_audit_filters(
        stmt,
        view="access",
        action="PASSWORD_LOGIN",
        outcome="REJECTED",
        actor_id=uuid4(),
        q="heizen",
        recorded_from=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        recorded_before=datetime(2026, 12, 5, 0, 0, tzinfo=UTC),
    )
    sql = str(filtered.compile())
    assert "admin_audit_events.resource" in sql
    assert "admin_audit_events.action" in sql
    assert "admin_audit_events.outcome" in sql
    assert "admin_audit_events.actor_id" in sql
    assert "admin_audit_events.recorded_at" in sql
