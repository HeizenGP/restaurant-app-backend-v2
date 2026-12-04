"""Validate simulated collection methods without collecting bank-card details."""

import re

from restaurant_app.modules.m06_payments.domain.errors import InvalidPaymentRequestError

ALLOWED_METHODS = frozenset({"EFECTIVO", "YAPE", "PLIN", "TARJETA"})


def validate_collection_method(
    method_code: str, reference_code: str | None
) -> tuple[str, str | None]:
    """Validate payment method and optional non-sensitive simulated reference."""
    method = method_code.strip().upper()
    if method not in ALLOWED_METHODS:
        raise InvalidPaymentRequestError("method_code must be EFECTIVO, YAPE, PLIN or TARJETA")
    if method == "EFECTIVO":
        if reference_code is not None:
            raise InvalidPaymentRequestError("EFECTIVO does not accept reference_code")
        return method, None
    if reference_code is None:
        raise InvalidPaymentRequestError("Este método requiere código de operación")
    code = reference_code.strip()
    if re.fullmatch(r"[A-Za-z0-9-]{4,12}", code) is None:
        raise InvalidPaymentRequestError(
            f"{method} requiere un código de operación válido (4 a 12 caracteres alfanuméricos)"
        )
    return method, code
