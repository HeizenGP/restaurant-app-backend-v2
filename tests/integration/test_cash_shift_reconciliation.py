"""Digital reconciliation is reported and preserved after closing a shift."""

from decimal import Decimal
from uuid import UUID

import asyncpg
import pytest

from tests.integration.test_m04_confirm_order import (
    actor,
    api_client,
    bearer,
    prepare_order,
    product,
    table,
)

pytest_plugins = ("tests.integration.test_initial_migration",)
pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_closing_reconciles_each_digital_method_without_hiding_discrepancies(
    database: asyncpg.Connection,
) -> None:
    _, email = await actor(database, "SUPER_ADMIN")
    product_id = await product(database, price="100.00")
    table_id = await table(database)

    with api_client() as client:
        staff = bearer(client, email)
        opened = client.post("/api/v1/cash-shifts", json={"initial_amount": "50.00"}, headers=staff)
        assert opened.status_code == 201, opened.text
        shift_id = opened.json()["id"]
        requested = client.post(
            "/api/v1/orders/waiter",
            json={
                "table_id": str(table_id),
                "items": [{"product_id": str(product_id), "quantity": 1}],
            },
            headers={**staff, "Idempotency-Key": "reconcile-order"},
        )
        assert requested.status_code == 201, requested.text
        order = requested.json()
        prepare_order(client, staff, order["id"])
        checkout = client.post(
            f"/api/v1/tables/{table_id}/account/checkout",
            json={
                "account_id": order["table_account_id"],
                "payments": [
                    {"amount": "10.00", "method_code": "EFECTIVO"},
                    {"amount": "40.00", "method_code": "YAPE", "reference_code": "1234"},
                    {"amount": "30.00", "method_code": "PLIN", "reference_code": "1235"},
                    {"amount": "20.00", "method_code": "TARJETA", "reference_code": "1236"},
                ],
            },
            headers={**staff, "Idempotency-Key": "reconcile-payment"},
        )
        assert checkout.status_code == 200, checkout.text

        close_path = f"/api/v1/cash-shifts/{shift_id}/close"
        invalid = client.post(
            close_path, json={"counted_cash": 60, "counted_yape": -1}, headers=staff
        )
        assert invalid.status_code == 422, invalid.text
        closed = client.post(
            close_path,
            json={"counted_cash": 60, "counted_yape": 39, "counted_plin": 31, "counted_card": 20},
            headers=staff,
        )
        assert closed.status_code == 200, closed.text
        body = closed.json()
        expected = {"EFECTIVO": 10, "YAPE": 40, "PLIN": 30, "TARJETA": 20}
        assert {key: Decimal(value) for key, value in body["totals"].items()} == expected
        assert {key: Decimal(value) for key, value in body["counted_by_method"].items()} == {
            "EFECTIVO": 60,
            "YAPE": 39,
            "PLIN": 31,
            "TARJETA": 20,
        }
        assert {key: Decimal(value) for key, value in body["differences_by_method"].items()} == {
            "EFECTIVO": 0,
            "YAPE": -1,
            "PLIN": 1,
            "TARJETA": 0,
        }
        assert Decimal(body["total_difference"]) == 0
        history = client.get("/api/v1/cash-shifts", headers=staff)
        assert history.status_code == 200, history.text
        saved = next(row for row in history.json() if row["id"] == shift_id)
        assert saved["closed_at"] == body["closed_at"]
        assert Decimal(saved["counted_cash"]) == Decimal(body["counted_cash"])
        for field in ("totals", "counted_by_method", "differences_by_method"):
            assert {key: Decimal(value) for key, value in saved[field].items()} == {
                key: Decimal(value) for key, value in body[field].items()
            }
        assert Decimal(saved["total_difference"]) == Decimal(body["total_difference"])


@pytest.mark.asyncio
async def test_shift_report_reconciles_mixed_sales_and_preserves_stock_at_close(
    database: asyncpg.Connection,
) -> None:
    _, email = await actor(database, "SUPER_ADMIN")
    _, cashier_email = await actor(database, "CASHIER")
    _, waiter_email = await actor(database, "WAITER")
    product_id = await product(database, price="40.00", stock=10)
    table_id = await table(database)
    report_path = "/api/v1/reports/shift-closures"

    with api_client() as client:
        staff = bearer(client, email)
        cashier = bearer(client, cashier_email)
        waiter = bearer(client, waiter_email)
        opened = client.post("/api/v1/cash-shifts", json={"initial_amount": 50}, headers=staff)
        assert opened.status_code == 201, opened.text
        shift_id = opened.json()["id"]
        assert client.get(report_path, headers=cashier).json()[0]["id"] == shift_id
        assert client.get(f"{report_path}/{shift_id}", headers=waiter).status_code == 403

        order = client.post(
            "/api/v1/orders/waiter",
            json={
                "table_id": str(table_id),
                "items": [{"product_id": str(product_id), "quantity": 2}],
            },
            headers={**staff, "Idempotency-Key": "report-order"},
        )
        assert order.status_code == 201, order.text
        prepare_order(client, staff, order.json()["id"])
        item = await database.fetchval(
            "SELECT id FROM public.order_items WHERE order_id=$1", UUID(order.json()["id"])
        )
        checkout_url = f"/api/v1/tables/{table_id}/account/checkout"
        account = order.json()["table_account_id"]
        first = client.post(
            checkout_url,
            json={
                "account_id": account,
                "items": [{"item_id": str(item), "quantity": 1}],
                "payments": [
                    {"method_code": "EFECTIVO", "amount": 20},
                    {"method_code": "YAPE", "amount": 20, "reference_code": "RPT1"},
                ],
            },
            headers={**staff, "Idempotency-Key": "report-mixed"},
        )
        assert first.status_code == 200, first.text
        preview = client.get(f"{report_path}/{shift_id}", headers=cashier)
        assert preview.status_code == 200, preview.text
        assert preview.json()["products"][0]["units"] == 1
        assert preview.json()["shift"]["counted_cash"] is None

        remainder = client.post(
            checkout_url,
            json={
                "account_id": account,
                "payments": [{"method_code": "TARJETA", "amount": 40, "reference_code": "RPT2"}],
            },
            headers={**staff, "Idempotency-Key": "report-remainder"},
        )
        assert remainder.status_code == 200, remainder.text
        for kind, amount in [("IN", 5), ("OUT", 2)]:
            move = client.post(
                "/api/v1/cash-shifts/current/movements",
                json={"kind": kind, "amount": amount, "reason": "Prueba de arqueo"},
                headers=staff,
            )
            assert move.status_code == 201, move.text
        close = client.post(
            f"/api/v1/cash-shifts/{shift_id}/close",
            json={"counted_cash": 72, "counted_yape": 21, "counted_card": 40},
            headers=staff,
        )
        assert close.status_code == 200, close.text
        adjusted = client.put(
            f"/api/v1/catalog/products/{product_id}/stock",
            json={"quantity": 12, "reason": "Ajuste posterior al cierre", "expected_quantity": 8},
            headers=staff,
        )
        assert adjusted.status_code == 200, adjusted.text
        report = client.get(f"{report_path}/{shift_id}", headers=cashier)
        assert report.status_code == 200, report.text
        data = report.json()
        assert data["as_of"] == close.json()["closed_at"]
        for field in ("totals", "counted_by_method", "differences_by_method"):
            assert {key: Decimal(value) for key, value in data["shift"][field].items()} == {
                key: Decimal(value) for key, value in close.json()[field].items()
            }
        assert data["shift"]["closed_by"] == close.json()["closed_by"]
        assert data["payment_counts"] == {"EFECTIVO": 1, "YAPE": 1, "TARJETA": 1}
        assert Decimal(data["collection_total"]) == 80
        assert Decimal(data["shift"]["expected_cash"]) == 73
        assert Decimal(data["shift"]["differences_by_method"]["EFECTIVO"]) == -1
        assert Decimal(data["shift"]["differences_by_method"]["YAPE"]) == 1
        assert "PLIN" not in data["shift"]["counted_by_method"]
        (item_report,) = data["products"]
        assert (item_report["units"], Decimal(item_report["sales_value"])) == (2, 80)
        assert (item_report["opening_stock"], item_report["order_debits"]) == (10, 2)
        assert (item_report["closing_stock"], item_report["adjustments"]) == (8, 0)
