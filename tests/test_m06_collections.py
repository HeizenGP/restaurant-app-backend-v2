"""08.08 cashier rules independent of HTTP and PostgreSQL adapters."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from restaurant_app.modules.m01_access.domain.entities import Principal, RoleCode, SessionKind
from restaurant_app.modules.m01_access.domain.errors import AuthorizationError
from restaurant_app.modules.m04_orders.public import OrderForCollection
from restaurant_app.modules.m06_payments.application.use_cases.get_payment_summary import (
    GetPaymentSummary,
)
from restaurant_app.modules.m06_payments.application.use_cases.record_collection import (
    RecordCollection,
)
from restaurant_app.modules.m06_payments.domain.entities import AdvancePayment, CollectionPayment
from restaurant_app.modules.m06_payments.domain.errors import (
    InvalidPaymentRequestError,
    PaymentConflictError,
    PaymentNotFoundError,
)


def principal(*roles: RoleCode, guest: bool = False) -> Principal:
    return Principal(
        user_id=None if guest else uuid4(),
        session_id=uuid4(),
        roles=frozenset(roles),
        kind=SessionKind.GUEST if guest else SessionKind.USER,
    )


def order(owner: Principal, *, status: str = "CONFIRMED") -> OrderForCollection:
    return OrderForCollection(
        id=uuid4(),
        modality="LOCAL",
        status=status,
        total_amount=Decimal("10.01"),
        customer_user_id=owner.user_id,
        guest_session_id=owner.session_id if owner.user_id is None else None,
    )


def ports(
    record: OrderForCollection, paid: Decimal = Decimal("0.00")
) -> tuple[SimpleNamespace, SimpleNamespace, SimpleNamespace]:
    orders = SimpleNamespace(get_order_for_collection=AsyncMock(return_value=record))
    payments = SimpleNamespace(
        find_request=AsyncMock(return_value=None),
        sum_paid=AsyncMock(return_value=paid),
        record_collection=AsyncMock(),
        list_payments=AsyncMock(return_value=[]),
    )
    handovers = SimpleNamespace(has_handover=AsyncMock(return_value=False))
    return orders, payments, handovers


@pytest.mark.asyncio
async def test_cashier_records_partial_and_final_amount_without_overpayment() -> None:
    owner = principal(RoleCode.CUSTOMER)
    cashier = principal(RoleCode.CASHIER)
    record = order(owner)
    orders, payments, handovers = ports(record, Decimal("5.01"))
    handovers.has_handover.return_value = True
    handler = RecordCollection(orders, payments, handovers)
    result = await handler(
        actor=cashier,
        order_id=record.id,
        amount=Decimal("5.000"),
        method_code=" EFECTIVO ",
        request_key="collection-1",
    )
    assert result.order_id == record.id
    assert payments.record_collection.await_args.kwargs["amount"] == Decimal("5.00")
    assert payments.record_collection.await_args.kwargs["method_code"] == "EFECTIVO"
    assert orders.get_order_for_collection.await_args_list[0].kwargs == {"lock": True}
    payments.sum_paid.return_value = Decimal("5.02")
    with pytest.raises(PaymentConflictError):
        await handler(
            actor=cashier,
            order_id=record.id,
            amount=Decimal("5.00"),
            method_code="EFECTIVO",
            request_key="collection-2",
        )
    payments.sum_paid.return_value = Decimal("10.01")
    with pytest.raises(PaymentConflictError):
        await handler(
            actor=cashier,
            order_id=record.id,
            amount=Decimal("0.01"),
            method_code="EFECTIVO",
            request_key="collection-3",
        )


@pytest.mark.asyncio
async def test_collection_guards_role_state_and_money_before_write() -> None:
    owner = principal(RoleCode.CUSTOMER)
    cashier = principal(RoleCode.CASHIER)
    record = order(owner)
    orders, payments, handovers = ports(record)
    handler = RecordCollection(orders, payments, handovers)
    with pytest.raises(AuthorizationError):
        await handler(
            actor=principal(RoleCode.ADMIN),
            order_id=record.id,
            amount=Decimal("1.00"),
            method_code="EFECTIVO",
            request_key="role",
        )
    for invalid in (Decimal("0"), Decimal("-1"), Decimal("0.001"), Decimal("NaN")):
        with pytest.raises(InvalidPaymentRequestError):
            await handler(
                actor=cashier,
                order_id=record.id,
                amount=invalid,
                method_code="EFECTIVO",
                request_key="money",
            )
    with pytest.raises(InvalidPaymentRequestError):
        await handler(
            actor=cashier,
            order_id=record.id,
            amount=Decimal("1.00"),
            method_code=" ",
            request_key="method",
        )
    with pytest.raises(InvalidPaymentRequestError):
        await handler(
            actor=cashier,
            order_id=record.id,
            amount=Decimal("1.00"),
            method_code="EFECTIVO",
            request_key=" ",
        )
    orders.get_order_for_collection.return_value = order(owner, status="REQUESTED")
    with pytest.raises(PaymentConflictError):
        await handler(
            actor=cashier,
            order_id=record.id,
            amount=Decimal("1.00"),
            method_code="EFECTIVO",
            request_key="state",
        )
    payments.record_collection.assert_not_awaited()


@pytest.mark.asyncio
async def test_replay_does_not_record_again_and_payment_state_is_derived() -> None:
    owner = principal(RoleCode.CUSTOMER)
    cashier = principal(RoleCode.CASHIER)
    record = order(owner)
    orders, payments, handovers = ports(record)
    payments.find_request.return_value = record.id
    payment = CollectionPayment(
        uuid4(), record.id, Decimal("10.01"), "EFECTIVO", cashier.user_id, datetime.now(UTC)
    )
    payments.list_payments.return_value = [payment]
    summary = await RecordCollection(orders, payments, handovers)(
        actor=cashier,
        order_id=record.id,
        amount=Decimal("10.01"),
        method_code="EFECTIVO",
        request_key="replay",
    )
    assert summary.balance == Decimal("0.00")
    assert summary.payment_status == "PAID"
    payments.record_collection.assert_not_awaited()
    payments.list_payments.return_value = []
    summary = await GetPaymentSummary(orders, payments)(actor=owner, order_id=record.id)
    assert summary.payment_status == "UNPAID"
    advance = AdvancePayment(
        uuid4(), record.id, Decimal("5.01"), cashier.user_id, datetime.now(UTC)
    )
    payments.list_payments.return_value = [advance]
    summary = await GetPaymentSummary(orders, payments)(actor=owner, order_id=record.id)
    assert summary.payment_status == "PARTIAL"
    with pytest.raises(PaymentNotFoundError):
        await GetPaymentSummary(orders, payments)(
            actor=principal(RoleCode.CUSTOMER), order_id=record.id
        )
    assert (await GetPaymentSummary(orders, payments)(actor=cashier, order_id=record.id)) == summary


@pytest.mark.asyncio
async def test_pickup_collection_requires_handover_and_allows_mixed_partial_payments() -> None:
    owner = principal(RoleCode.CUSTOMER)
    cashier = principal(RoleCode.CASHIER)
    record = replace(order(owner), modality="PICKUP")
    orders, payments, handovers = ports(record, Decimal("5.01"))
    handler = RecordCollection(orders, payments, handovers)
    with pytest.raises(PaymentConflictError):
        await handler(
            actor=cashier,
            order_id=record.id,
            amount=Decimal("5.00"),
            method_code="EFECTIVO",
            request_key="before-handover",
        )
    handovers.has_handover.assert_awaited_with(record.id, kind="PICKED_UP")
    handovers.has_handover.return_value = True
    # Partial leg (e.g. mixed payment) is allowed up to remaining balance
    await handler(
        actor=cashier,
        order_id=record.id,
        amount=Decimal("2.00"),
        method_code="EFECTIVO",
        request_key="partial",
    )
    assert payments.record_collection.await_args.kwargs["amount"] == Decimal("2.00")
    # Overpayment is still rejected
    with pytest.raises(PaymentConflictError):
        await handler(
            actor=cashier,
            order_id=record.id,
            amount=Decimal("5.01"),
            method_code="EFECTIVO",
            request_key="overpay",
        )
    await handler(
        actor=cashier,
        order_id=record.id,
        amount=Decimal("5.00"),
        method_code="EFECTIVO",
        request_key="final",
    )
    assert payments.record_collection.await_args.kwargs["amount"] == Decimal("5.00")


@pytest.mark.asyncio
async def test_delivery_collection_is_allowed_before_delivery_once_kitchen_ready() -> None:
    owner = principal(RoleCode.CUSTOMER)
    cashier = principal(RoleCode.CASHIER)
    record = replace(order(owner), modality="DELIVERY")
    orders, payments, handovers = ports(record, Decimal("5.01"))
    kitchen = SimpleNamespace(
        get_progress=AsyncMock(return_value=SimpleNamespace(status="PREPARING"))
    )
    handler = RecordCollection(orders, payments, handovers, kitchen=kitchen)
    with pytest.raises(PaymentConflictError):
        await handler(
            actor=cashier,
            order_id=record.id,
            amount=Decimal("5.00"),
            method_code="EFECTIVO",
            request_key="before-ready",
        )
    kitchen.get_progress.return_value = SimpleNamespace(status="READY")
    await handler(
        actor=cashier,
        order_id=record.id,
        amount=Decimal("5.00"),
        method_code="EFECTIVO",
        request_key="ready-before-delivery",
    )
    assert payments.record_collection.await_args.kwargs["amount"] == Decimal("5.00")


@pytest.mark.asyncio
async def test_table_checkout_allows_charging_ready_orders_while_others_are_in_kitchen() -> None:
    from restaurant_app.modules.m06_payments.application.use_cases.record_table_account_payment.checkout import (
        RecordTableCheckout,
    )
    from restaurant_app.modules.m06_payments.domain.entities import (
        TableAccountChargeState,
        TableAccountLine,
        TableAccountOrder,
        TableAccountSummary,
    )

    cashier = principal(RoleCode.CASHIER)
    table_id = uuid4()
    account_id = uuid4()
    ready_order_id = uuid4()
    cooking_order_id = uuid4()
    ready_item_id = uuid4()
    cooking_item_id = uuid4()
    now = datetime.now(UTC)

    state = TableAccountChargeState(
        id=account_id,
        table_id=table_id,
        order_ids=(ready_order_id, cooking_order_id),
        order_statuses=("CONFIRMED", "CONFIRMED"),
        total_amount=Decimal("45.00"),
        paid_amount=Decimal("0.00"),
        unserved_order_ids=(cooking_order_id,),
        ready_order_ids=(ready_order_id,),
    )
    summary = TableAccountSummary(
        id=account_id,
        table_id=table_id,
        table_code="M1",
        status="OPEN",
        customer_user_id=None,
        guest_session_id=None,
        opened_at=now,
        closed_at=None,
        total_amount=Decimal("45.00"),
        advance_amount=Decimal("0.00"),
        paid_amount=Decimal("0.00"),
        balance=Decimal("45.00"),
        supports_item_selection=True,
        orders=(
            TableAccountOrder(
                id=ready_order_id,
                status="CONFIRMED",
                total_amount=Decimal("30.00"),
                paid_amount=Decimal("0.00"),
                created_at=now,
                kitchen_status="READY",
                fulfillment_kind=None,
                lines=(
                    TableAccountLine(
                        product_id=uuid4(),
                        product_name="Chaufa",
                        quantity=1,
                        unit_price=Decimal("30.00"),
                        item_id=ready_item_id,
                        paid_quantity=0,
                    ),
                ),
            ),
            TableAccountOrder(
                id=cooking_order_id,
                status="CONFIRMED",
                total_amount=Decimal("15.00"),
                paid_amount=Decimal("0.00"),
                created_at=now,
                kitchen_status="PREPARING",
                fulfillment_kind=None,
                lines=(
                    TableAccountLine(
                        product_id=uuid4(),
                        product_name="Wantan",
                        quantity=1,
                        unit_price=Decimal("15.00"),
                        item_id=cooking_item_id,
                        paid_quantity=0,
                    ),
                ),
            ),
        ),
        payments=(),
    )
    repo = SimpleNamespace(
        lock_checkout=AsyncMock(),
        find_request=AsyncMock(return_value=None),
        open_account_state=AsyncMock(return_value=state),
        get_summary=AsyncMock(return_value=summary),
        record_payment=AsyncMock(return_value=uuid4()),
        record_allocations=AsyncMock(),
        settle=AsyncMock(),
    )
    checkout = RecordTableCheckout(repo)

    # Full-balance checkout without items is rejected while another order is in kitchen
    with pytest.raises(PaymentConflictError):
        await checkout(
            actor=cashier,
            table_id=table_id,
            account_id=account_id,
            key="k-full",
            legs=((Decimal("45.00"), "EFECTIVO", None),),
            items={},
        )

    # Attempting to charge an item from the order still in kitchen is rejected
    with pytest.raises(PaymentConflictError):
        await checkout(
            actor=cashier,
            table_id=table_id,
            account_id=account_id,
            key="k-cooking",
            legs=((Decimal("15.00"), "EFECTIVO", None),),
            items={cooking_item_id: 1},
        )

    # Charging the READY (even unserved) order succeeds and does NOT settle the table
    await checkout(
        actor=cashier,
        table_id=table_id,
        account_id=account_id,
        key="k-ready",
        legs=((Decimal("30.00"), "YAPE", "123456"),),
        items={ready_item_id: 1},
    )
    repo.record_payment.assert_awaited_once()
    repo.record_allocations.assert_awaited_once()
    repo.settle.assert_not_awaited()
