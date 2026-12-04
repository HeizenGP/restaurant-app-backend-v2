"""Pure M02 catalog values; stock is a finished-product quantity."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Category:
    id: UUID
    name: str
    is_active: bool = True
    sort_order: int = 0


@dataclass(frozen=True, slots=True)
class Product:
    id: UUID
    category_id: UUID
    name: str
    price: Decimal
    stock_qty: int
    is_available: bool
    image_url: str | None = None
    description: str | None = None
    minimum_stock: int = 10
    requires_kitchen: bool = True
