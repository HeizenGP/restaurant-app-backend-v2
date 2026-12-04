"""The table board follows active payments and the chargeable quantities."""

from decimal import Decimal

import asyncpg
import pytest

from tests.integration.test_m04_confirm_order import (
    actor,
    api_client,
    bearer,
    open_register,
    prepare_order,
    product,
    table,
)

pytest_plugins = ("tests.integration.test_initial_migration",)
pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_table_overview_excludes_pending_cooking_and_paid_quantities(
    database: asyncpg.Connection,
) -> None:
    ready_product = await product(database, price="10.00", stock=8)
    pending_product = await product(database, price="15.00", stock=8)
    await database.execute(
        "UPDATE public.products SET name='Sopa especial' WHERE id=$1", pending_product
    )
    table_id = await table(database)
    available_table_id = await table(database)
    _, waiter_email = await actor(database, "WAITER")
    _, cashier_email = await actor(database, "CASHIER")
    _, cook_email = await actor(database, "KITCHEN")
    _, customer_email = await actor(database, "CUSTOMER")
    path = "/api/v1/tables/staff/overview"

    with api_client() as client:
        waiter = bearer(client, waiter_email)
        cashier = bearer(client, cashier_email)
        cook = bearer(client, cook_email)
        customer = bearer(client, customer_email)
        assert client.get(path).status_code == 401
        assert client.get(path, headers=customer).status_code == 403
        open_register(client, cashier)

        def overview(headers: dict[str, str], target: str = str(table_id)) -> dict:
            response = client.get(path, headers=headers)
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "private, no-store"
            return next(item for item in response.json() if item["id"] == target)

        empty = overview(cashier, str(available_table_id))
        assert empty["is_occupied"] is False
        assert empty["occupancy_started_at"] is None
        assert empty["overview"] == {
            "balance": "0.00",
            "ready_to_charge": "0.00",
            "kitchen_orders": [],
        }

        def order(key: str, item_id: str, quantity: int) -> str:
            result = client.post(
                "/api/v1/orders/waiter",
                headers={**waiter, "Idempotency-Key": key},
                json={
                    "table_id": str(table_id),
                    "items": [{"product_id": item_id, "quantity": quantity}],
                },
            )
            assert result.status_code == 201, result.text
            return result.json()["id"]

        ready_order = order("overview-ready", str(ready_product), 2)
        pending_order = order("overview-pending", str(pending_product), 1)
        prepare_order(client, cook, ready_order)

        occupied = overview(waiter)
        assert occupied["is_occupied"] is True
        assert occupied["occupancy_started_at"] is not None
        assert occupied["overview"] == {
            "balance": "35.00",
            "ready_to_charge": "20.00",
            "kitchen_orders": [
                {
                    "id": pending_order,
                    "stage": "RECEIVED",
                    "products": [{"name": "Sopa especial", "quantity": 1}],
                }
            ],
        }

        account_path = f"/api/v1/tables/{table_id}/account"
        account = client.get(account_path, headers=cashier).json()
        ready_line = next(item for item in account["orders"] if item["id"] == ready_order)
        checkout = client.post(
            f"{account_path}/checkout",
            headers={**cashier, "Idempotency-Key": "overview-partial"},
            json={
                "account_id": account["id"],
                "payments": [
                    {"amount": "6.00", "method_code": "EFECTIVO"},
                    {"amount": "4.00", "method_code": "YAPE", "reference_code": "4210"},
                ],
                "items": [{"item_id": ready_line["lines"][0]["item_id"], "quantity": 1}],
            },
        )
        assert checkout.status_code == 200, checkout.text
        partial = overview(cashier)
        assert partial["occupancy_started_at"] == occupied["occupancy_started_at"]
        assert Decimal(partial["overview"]["balance"]) == Decimal(25)
        assert Decimal(partial["overview"]["ready_to_charge"]) == Decimal(10)

        prepare_order(client, cook, pending_order)
        all_ready = overview(waiter)["overview"]
        assert Decimal(all_ready["ready_to_charge"]) == Decimal(25)
        assert all_ready["kitchen_orders"] == []

        closed = client.post(
            f"{account_path}/checkout",
            headers={**cashier, "Idempotency-Key": "overview-final"},
            json={
                "account_id": account["id"],
                "payments": [{"amount": "25", "method_code": "EFECTIVO"}],
            },
        )
        assert closed.status_code == 200, closed.text
        released = overview(cashier)
        assert released["is_occupied"] is False
        assert released["occupancy_started_at"] is None
        assert Decimal(released["overview"]["balance"]) == 0
