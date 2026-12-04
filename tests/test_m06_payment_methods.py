"""Unit tests for simulated payment method validation."""

import pytest

from restaurant_app.modules.m06_payments.domain.errors import InvalidPaymentRequestError
from restaurant_app.modules.m06_payments.domain.payment_methods import validate_collection_method


@pytest.mark.parametrize(
    ("method", "reference", "expected"),
    [
        (" efectivo ", None, ("EFECTIVO", None)),
        ("yape", "01234567", ("YAPE", "01234567")),
        ("yape", "987654321", ("YAPE", "987654321")),
        ("PLIN", "OP-912345", ("PLIN", "OP-912345")),
        ("tarjeta", "123456789", ("TARJETA", "123456789")),
        ("tarjeta", "000123", ("TARJETA", "000123")),
    ],
)
def test_valid_methods(
    method: str, reference: str | None, expected: tuple[str, str | None]
) -> None:
    assert validate_collection_method(method, reference) == expected


@pytest.mark.parametrize(
    ("method", "reference"),
    [
        ("SIMULADO", None),
        ("BITCOIN", None),
        ("EFECTIVO", "123456789"),
        ("YAPE", None),
        ("YAPE", "123"),
        ("YAPE", "\uff1987654321"),
        ("YAPE", "987 654 321"),
        ("PLIN", "1234567890123"),
        ("TARJETA", None),
        ("TARJETA", "123"),
        ("TARJETA", "1234567890123456"),
        ("TARJETA", "1234*5678"),
    ],
)
def test_invalid_methods(method: str, reference: str | None) -> None:
    with pytest.raises(InvalidPaymentRequestError):
        validate_collection_method(method, reference)
