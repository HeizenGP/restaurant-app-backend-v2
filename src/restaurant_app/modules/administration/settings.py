"""Read operational configuration inside the calling transaction."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from restaurant_app.core.database import Base

DEFAULT_AREAS: list[dict[str, Any]] = [
    {
        "id": "salon-principal",
        "name": "Salón Principal",
        "description": "Área principal de mesas",
        "is_active": True,
        "sort_order": 0,
    },
    {
        "id": "terraza",
        "name": "Terraza",
        "description": "Zona exterior / abierta",
        "is_active": True,
        "sort_order": 1,
    },
    {
        "id": "barra",
        "name": "Barra",
        "description": "Atención rápida en barra",
        "is_active": True,
        "sort_order": 2,
    },
    {
        "id": "vip",
        "name": "VIP",
        "description": "Salón privado",
        "is_active": True,
        "sort_order": 3,
    },
]

DEFAULT_ROLE_PERMISSIONS: dict[str, Any] = {
    "roles": [
        {
            "id": "WAITER",
            "name": "Mozo",
            "description": "Atención en salón y mesas",
            "base_role": "WAITER",
            "is_system": True,
            "modules": ["tables", "orders"],
        },
        {
            "id": "KITCHEN",
            "name": "Cocina",
            "description": "Monitor KDS y preparación de comandas",
            "base_role": "KITCHEN",
            "is_system": True,
            "modules": ["kitchen"],
        },
        {
            "id": "CASHIER",
            "name": "Cajero",
            "description": "Cobros, turnos de caja y pedidos",
            "base_role": "CASHIER",
            "is_system": True,
            "modules": ["tables", "orders", "payments"],
        },
        {
            "id": "ADMIN",
            "name": "Administrador",
            "description": "Gestión completa del restaurante",
            "base_role": "ADMIN",
            "is_system": True,
            "modules": [
                "dashboard",
                "tables",
                "orders",
                "kitchen",
                "payments",
                "products",
                "staff",
                "reports",
                "audit",
                "settings",
            ],
        },
    ],
    "user_profiles": {},
}


class RestaurantSetting(Base):
    __tablename__ = "restaurant_settings"
    __table_args__ = {"schema": "public"}  # noqa: RUF012

    section: Mapped[str] = mapped_column(String(32), primary_key=True)
    configuration: Mapped[dict[str, Any]] = mapped_column(JSONB)


async def get_setting(
    session: AsyncSession, section: str, *, share_lock: bool = False
) -> Mapping[str, Any]:
    statement = select(RestaurantSetting.configuration).where(RestaurantSetting.section == section)
    if share_lock:
        statement = statement.with_for_update(read=True)
    return (await session.execute(statement)).scalar_one()


async def get_setting_or_default(
    session: AsyncSession,
    section: str,
    default: Mapping[str, Any],
    *,
    share_lock: bool = False,
) -> Mapping[str, Any]:
    statement = select(RestaurantSetting.configuration).where(RestaurantSetting.section == section)
    if share_lock:
        statement = statement.with_for_update(read=True)
    value = (await session.execute(statement)).scalar_one_or_none()
    return default if value is None else value


async def enabled_staff_payment_methods(session: AsyncSession) -> list[str]:
    data = await get_setting(session, "payment-methods", share_lock=True)
    return list(data["enabled"])


async def enabled_modalities(session: AsyncSession) -> list[str]:
    data = await get_setting_or_default(
        session,
        "modalities",
        {"enabled": ["LOCAL", "PICKUP", "DELIVERY"]},
        share_lock=True,
    )
    return list(data.get("enabled", ["LOCAL", "PICKUP", "DELIVERY"]))
