"""Shared predicate for financial totals and live balances."""

from sqlalchemy import select
from sqlalchemy.sql.elements import ColumnElement

from restaurant_app.modules.m06_payments.adapters.outbound.models import (
    PaymentModel,
    PaymentVoidModel,
)


def active_payment() -> ColumnElement[bool]:
    return (
        ~select(PaymentVoidModel.payment_id)
        .where(PaymentVoidModel.payment_id == PaymentModel.id)
        .exists()
    )
