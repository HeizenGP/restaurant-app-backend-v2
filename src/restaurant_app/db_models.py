"""Import registry for Alembic; mappings remain owned by their adapters."""

from restaurant_app.modules.administration.audit_store import AuditEvent
from restaurant_app.modules.administration.routes import WorkShift
from restaurant_app.modules.administration.settings import RestaurantSetting
from restaurant_app.modules.m01_access.adapters.outbound.models import (
    AuthSessionModel,
    RoleModel,
    UserAddressModel,
    UserModel,
    UserRoleModel,
)
from restaurant_app.modules.m02_catalog_stock.adapters.outbound.models import (
    CategoryModel,
    ProductModel,
    StockMovementModel,
)
from restaurant_app.modules.m03_tables.adapters.outbound.models import (
    RestaurantTableModel,
    TableAccountModel,
)
from restaurant_app.modules.m04_orders.adapters.outbound.models import (
    OrderItemModel,
    OrderModel,
)
from restaurant_app.modules.m05_kitchen.adapters.outbound.models import KitchenTicketModel
from restaurant_app.modules.m06_payments.adapters.outbound.models import (
    CashShiftModel,
    PaymentModel,
    PaymentVoidModel,
    TablePaymentAllocation,
)
from restaurant_app.modules.m07_fulfillment.adapters.outbound.models import (
    FulfillmentModel,
)
from restaurant_app.shared.adapters.outbound.models import IdempotencyRequestModel

__all__ = [
    "AuditEvent",
    "AuthSessionModel",
    "CashShiftModel",
    "RestaurantSetting",
    "TablePaymentAllocation",
    "WorkShift",
    "CategoryModel",
    "FulfillmentModel",
    "IdempotencyRequestModel",
    "KitchenTicketModel",
    "OrderItemModel",
    "OrderModel",
    "PaymentModel",
    "PaymentVoidModel",
    "ProductModel",
    "RestaurantTableModel",
    "RoleModel",
    "StockMovementModel",
    "TableAccountModel",
    "UserAddressModel",
    "UserModel",
    "UserRoleModel",
]
