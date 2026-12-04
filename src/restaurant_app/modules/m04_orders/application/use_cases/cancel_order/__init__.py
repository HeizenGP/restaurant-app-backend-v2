"""Cancel an approved or confirmed (sent-to-kitchen) order safely."""

from restaurant_app.modules.m04_orders.application.use_cases.cancel_order.handler import CancelOrder

__all__ = ["CancelOrder"]
