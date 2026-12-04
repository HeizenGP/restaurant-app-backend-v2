"""Unit tests for dashboard period bounds and response schema."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from restaurant_app.main import app
from restaurant_app.modules.reports.routes import (
    DashboardStatsResponse,
    _resolve_period_bounds,
)


def test_dashboard_route_supports_period_query_in_openapi() -> None:
    paths = app.openapi()["paths"]
    assert "/api/v1/reports/dashboard" in paths
    params = paths["/api/v1/reports/dashboard"]["get"].get("parameters", [])
    names = {p["name"] for p in params}
    assert "period" in names


def test_resolve_period_bounds_today_7d_30d() -> None:
    lima = ZoneInfo("America/Lima")
    now = datetime(2026, 12, 4, 15, 30, tzinfo=lima)

    start_1d, prev_start_1d, prev_end_1d = _resolve_period_bounds("today", now)
    assert start_1d == datetime(2026, 12, 4, 5, 0, tzinfo=UTC)
    assert prev_start_1d == datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
    assert prev_end_1d == start_1d

    start_7d, prev_start_7d, prev_end_7d = _resolve_period_bounds("7d", now)
    assert (prev_end_7d - prev_start_7d).days == 7
    assert (start_1d - start_7d).days == 6

    start_30d, prev_start_30d, prev_end_30d = _resolve_period_bounds("30d", now)
    assert (prev_end_30d - prev_start_30d).days == 30
    assert (start_1d - start_30d).days == 29


def test_dashboard_response_model_backward_compatible_defaults() -> None:
    resp = DashboardStatsResponse(
        today_sales=150.0,
        today_orders_count=5,
        active_orders_count=2,
        occupied_tables_count=3,
        total_tables_count=10,
        total_products_count=25,
        low_stock_count=1,
        orders_by_modality={"LOCAL": 3},
        orders_by_status={"CLOSED": 3},
        top_products=[],
        recent_orders=[],
    )
    assert resp.period == "today"
    assert resp.sales_delta_pct is None
    assert resp.cash_shift_open is False
    assert resp.sales_by_method == {}
