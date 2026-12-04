"""Track partial kitchen and waiter service for one table order."""

from uuid import UUID

import asyncpg
import pytest

from tests.integration.test_m04_confirm_order import (
    actor,
    api_client,
    bearer,
    open_register,
    product,
    table,
)

pytest_plugins = ("tests.integration.test_initial_migration",)
pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_mixed_order_partial_progress_and_direct_delivery(
    database: asyncpg.Connection,
) -> None:
    plate = await product(database, stock=10)
    drink = await product(database, stock=10)
    table_id, other_table = await table(database), await table(database)
    waiter_id, waiter_email = await actor(database, "WAITER")
    cook_id, cook_email = await actor(database, "KITCHEN")
    _, admin_email = await actor(database, "ADMIN")
    _, cashier_email = await actor(database, "CASHIER")
    with api_client() as client:
        waiter = bearer(client, waiter_email)
        cook = bearer(client, cook_email)
        admin = bearer(client, admin_email)
        cashier = bearer(client, cashier_email)
        open_register(client, cashier)
        configured = client.patch(
            f"/api/v1/catalog/products/{drink}",
            json={"requires_kitchen": False},
            headers=admin,
        )
        assert configured.status_code == 200, configured.text
        assert configured.json()["requires_kitchen"] is False

        def submit(target, key, items):
            res = client.post(
                "/api/v1/orders/waiter",
                json={
                    "table_id": str(target),
                    "items": [{"product_id": str(item), "quantity": qty} for item, qty in items],
                },
                headers={**waiter, "Idempotency-Key": key},
            )
            assert res.status_code == 201, res.text
            return res.json()

        order = submit(table_id, "mixed", [(plate, 2), (drink, 2)])
        other = submit(other_table, "drinks-only", [(drink, 1)])
        listed = client.get("/api/v1/kitchen/tickets", headers=cook)
        assert listed.status_code == 200, listed.text
        (ticket,) = listed.json()
        assert ticket["order_id"] == order["id"]
        assert ticket["registered_by_name"]
        (line,) = ticket["lines"]
        assert line["product_id"] == str(plate)
        item_url = f"/api/v1/kitchen/tickets/{ticket['id']}/items/{line['item_id']}"
        direct_url = f"/api/v1/kitchen/tickets/tables/{table_id}/direct"
        direct = client.get(direct_url, headers=waiter)
        assert direct.status_code == 200, direct.text
        (drink_line,) = direct.json()
        assert drink_line["quantity"] == 2 and drink_line["delivered"] == 0
        assert drink_line["registered_by_name"] == ticket["registered_by_name"]
        assert client.get(direct_url, headers=cook).status_code == 403
        assert (
            client.put(
                item_url, json={"stage": "STARTED", "quantity": 1}, headers=waiter
            ).status_code
            == 403
        )

        def advance(stage, quantity, expected=200):
            res = client.put(item_url, json={"stage": stage, "quantity": quantity}, headers=cook)
            assert res.status_code == expected, res.text
            return res.json()

        advance("READY", 1, 409)
        started = advance("STARTED", 1)
        assert started["status"] == "PREPARING"
        partial = advance("READY", 1)
        assert partial["status"] == "PREPARING"
        assert partial["lines"][0]["ready"] == 1
        assert advance("DELIVERED", 1)["lines"][0]["delivered"] == 1
        assert advance("DELIVERED", 1)["lines"][0]["delivered"] == 1
        advance("DELIVERED", 2, 409)

        direct_item_url = f"{direct_url}/{drink_line['id']}"
        for _ in range(2):
            first_drink = client.put(direct_item_url, json={"quantity": 1}, headers=waiter)
            assert first_drink.status_code == 200, first_drink.text
            assert first_drink.json()[0]["delivered"] == 1

        advance("STARTED", 2)
        ready = advance("READY", 2)
        assert ready["status"] == "READY"
        overview = client.get("/api/v1/tables/staff/overview", headers=waiter)
        assert overview.status_code == 200, overview.text
        this_table = next(x for x in overview.json() if x["id"] == str(table_id))
        balance = this_table["overview"]["balance"]
        assert this_table["overview"]["ready_to_charge"] == balance
        checkout_body = {
            "account_id": order["table_account_id"],
            "payments": [{"amount": balance, "method_code": "EFECTIVO"}],
        }
        for _ in range(2):
            paid = client.post(
                f"/api/v1/tables/{table_id}/account/checkout",
                json=checkout_body,
                headers={**cashier, "Idempotency-Key": "ready-before-delivery"},
            )
            assert paid.status_code == 200, paid.text
            assert paid.json()["balance"] == "0.00"
            assert paid.json()["status"] == "OPEN"
        assert (
            await database.fetchval(
                "SELECT is_occupied FROM public.restaurant_tables WHERE id=$1", table_id
            )
        ) is True
        assert (
            await database.fetchval(
                "SELECT count(*) FROM public.payments WHERE table_account_id=$1",
                UUID(order["table_account_id"]),
            )
        ) == 1

        done = client.put(direct_item_url, json={"quantity": 2}, headers=waiter)
        assert done.status_code == 200, done.text
        assert done.json() == []
        assert (
            await database.fetchval(
                "SELECT count(*) FROM public.fulfillments WHERE order_id=$1", UUID(order["id"])
            )
            == 0
        )
        assert advance("DELIVERED", 2)["lines"][0]["delivered"] == 2
        overview = client.get("/api/v1/tables/staff/overview", headers=waiter)
        assert overview.status_code == 200, overview.text
        this_table = next(x for x in overview.json() if x["id"] == str(table_id))
        assert this_table["overview"]["ready_to_charge"] == this_table["overview"]["balance"]
        assert client.get("/api/v1/kitchen/tickets", headers=cook).json() == []
        assert this_table["is_occupied"] is False
        assert (
            await database.fetchval(
                "SELECT status FROM public.table_accounts WHERE id=$1",
                UUID(order["table_account_id"]),
            )
        ) == "PAID"

        paid_direct = client.post(
            f"/api/v1/tables/{other_table}/account/payments",
            json={"amount": other["total_amount"], "method_code": "EFECTIVO"},
            headers={**cashier, "Idempotency-Key": "direct-ready-before-delivery"},
        )
        assert paid_direct.status_code == 200, paid_direct.text
        assert paid_direct.json()["status"] == "OPEN"
        direct_other = f"/api/v1/kitchen/tickets/tables/{other_table}/direct"
        (other_item,) = client.get(direct_other, headers=waiter).json()
        final = client.put(
            f"{direct_other}/{other_item['id']}", json={"quantity": 1}, headers=waiter
        )
        assert final.status_code == 200, final.text

    for order_id, delivering_user in [(order["id"], cook_id), (other["id"], waiter_id)]:
        assert (
            await database.fetchval(
                "SELECT recorded_by_user_id FROM public.fulfillments WHERE order_id=$1 AND kind='SERVED'",
                UUID(order_id),
            )
            == delivering_user
        )
    assert (
        await database.fetchval(
            "SELECT count(*) FROM public.item_service_events "
            "WHERE item_id=$1 AND stage='DELIVERED' AND actor_id=$2",
            UUID(line["item_id"]),
            cook_id,
        )
        == 2
    )
