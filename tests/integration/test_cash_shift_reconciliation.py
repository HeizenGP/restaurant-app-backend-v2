"""Digital reconciliation is reported and preserved after closing a shift."""

from decimal import Decimal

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
