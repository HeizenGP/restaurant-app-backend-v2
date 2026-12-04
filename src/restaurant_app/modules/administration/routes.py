"""Administrative configuration and labor schedules."""

import base64
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import AwareDatetime, BaseModel, Field, HttpUrl
from sqlalchemy import ForeignKey, select, text, update
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column

from restaurant_app.core.database import Base
from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.modules.administration.settings import (
    DEFAULT_AREAS,
    DEFAULT_ROLE_PERMISSIONS,
    RestaurantSetting,
    get_setting,
    get_setting_or_default,
)
from restaurant_app.modules.m01_access.adapters.inbound.http.dependencies import (
    AdminPrincipal,
    CurrentPrincipal,
)
from restaurant_app.modules.m01_access.adapters.outbound.models import UserModel, UserRoleModel
from restaurant_app.modules.m03_tables.adapters.outbound.models import RestaurantTableModel

router = APIRouter(prefix="/administration", tags=["Administration"])

Section = Literal["restaurant", "payment-methods", "modalities", "areas", "role-permissions"]

ModuleKey = Literal[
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
]
BaseStaffRole = Literal["WAITER", "KITCHEN", "CASHIER", "ADMIN"]


class RoleProfileConfig(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=200)
    base_role: BaseStaffRole
    is_system: bool = False
    modules: list[ModuleKey] = Field(min_length=1)


class RolePermissionsConfig(BaseModel):
    roles: list[RoleProfileConfig] = Field(min_length=1, max_length=40)
    user_profiles: dict[str, str] = Field(default_factory=dict)


class RestaurantDetails(BaseModel):
    trade_name: str | None = Field(default=None, max_length=160)
    legal_name: str | None = Field(default=None, max_length=200)
    ruc: str | None = Field(default=None, pattern=r"^\d{11}$")
    address: str | None = Field(default=None, max_length=350)
    phone: str | None = Field(default=None, max_length=30)
    logo_url: HttpUrl | None = None
    opening_hours: str | None = Field(default=None, max_length=500)


class PaymentMethods(BaseModel):
    enabled: set[Literal["EFECTIVO", "YAPE", "PLIN", "TARJETA"]] = Field(min_length=1)
    yape_number: str | None = Field(default=None, max_length=30)
    yape_holder: str | None = Field(default=None, max_length=120)
    plin_number: str | None = Field(default=None, max_length=30)
    plin_holder: str | None = Field(default=None, max_length=120)


class Modalities(BaseModel):
    enabled: set[Literal["LOCAL", "PICKUP", "DELIVERY"]] = Field(min_length=1)
    conditions: str | None = Field(default=None, max_length=1000)


class RestaurantArea(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=200)
    is_active: bool = True
    sort_order: int = Field(default=0, ge=0, le=999)


class AreasConfig(BaseModel):
    items: list[RestaurantArea] = Field(min_length=1, max_length=40)


@router.get("/settings/{section}")
async def read_business_setting(
    section: Section, actor: AdminPrincipal, session: DatabaseSession
) -> dict:
    if section == "areas":
        return dict(
            await get_setting_or_default(session, "areas", {"items": DEFAULT_AREAS})
        )
    if section == "role-permissions":
        return dict(
            await get_setting_or_default(
                session, "role-permissions", DEFAULT_ROLE_PERMISSIONS
            )
        )
    return dict(await get_setting(session, section))


@router.get("/role-permissions", response_model=RolePermissionsConfig)
async def read_role_permissions(
    actor: CurrentPrincipal, session: DatabaseSession
) -> RolePermissionsConfig:
    return RolePermissionsConfig.model_validate(
        await get_setting_or_default(
            session, "role-permissions", DEFAULT_ROLE_PERMISSIONS
        )
    )


@router.put("/settings/role-permissions", response_model=RolePermissionsConfig)
async def put_role_permissions(
    body: RolePermissionsConfig, actor: AdminPrincipal, session: DatabaseSession
) -> RolePermissionsConfig:
    cleaned_roles: list[RoleProfileConfig] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for role in body.roles:
        role_id = role.id.strip()
        name = role.name.strip()
        if not role_id or not name:
            raise HTTPException(422, "El identificador y nombre del rol son obligatorios.")
        if role_id in seen_ids or name.casefold() in seen_names:
            raise HTTPException(422, f"El rol '{name}' está duplicado.")
        seen_ids.add(role_id)
        seen_names.add(name.casefold())
        dedup_modules = list(dict.fromkeys(role.modules))
        cleaned_roles.append(
            RoleProfileConfig(
                id=role_id,
                name=name,
                description=role.description.strip() if role.description else None,
                base_role=role.base_role,
                is_system=role.is_system,
                modules=dedup_modules,
            )
        )
    valid_ids = {r.id for r in cleaned_roles}
    cleaned_assignments = {
        uid: pid for uid, pid in body.user_profiles.items() if pid in valid_ids
    }
    normalized = RolePermissionsConfig(
        roles=cleaned_roles,
        user_profiles=cleaned_assignments,
    )
    await _save_setting(session, "role-permissions", normalized)
    return normalized


@router.get("/restaurant")
async def read_public_restaurant(session: DatabaseSession) -> RestaurantDetails:
    return RestaurantDetails.model_validate(
        await get_setting_or_default(session, "restaurant", {})
    )


@router.get("/payment-methods")
async def read_payment_methods(session: DatabaseSession) -> PaymentMethods:
    return PaymentMethods.model_validate(await get_setting(session, "payment-methods"))


@router.get("/modalities")
async def read_public_modalities(session: DatabaseSession) -> Modalities:
    return Modalities.model_validate(
        await get_setting_or_default(
            session,
            "modalities",
            {"enabled": ["LOCAL", "PICKUP", "DELIVERY"], "conditions": None},
        )
    )


@router.get("/areas")
async def read_public_areas(session: DatabaseSession) -> AreasConfig:
    return AreasConfig.model_validate(
        await get_setting_or_default(session, "areas", {"items": DEFAULT_AREAS})
    )


class LogoUploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=160)
    content_type: str = Field(min_length=1, max_length=64)
    data_base64: str = Field(min_length=1)


class LogoUploadResponse(BaseModel):
    logo_url: str


@router.post("/settings/restaurant/logo", response_model=LogoUploadResponse)
async def upload_restaurant_logo(
    body: LogoUploadRequest,
    request: Request,
    actor: AdminPrincipal,
) -> LogoUploadResponse:
    allowed = {
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/jpg": "jpg",
        "image/webp": "webp",
        "image/gif": "gif",
    }
    ext = allowed.get(body.content_type.strip().lower())
    if ext is None:
        raise HTTPException(422, "Formato no soportado. Usa PNG, JPG, WEBP o GIF.")
    try:
        raw = base64.b64decode(body.data_base64, validate=True)
    except Exception as exc:
        raise HTTPException(422, "La imagen enviada no es válida.") from exc
    if not raw or len(raw) > 5 * 1024 * 1024:
        raise HTTPException(413, "El logotipo debe pesar menos de 5 MB.")

    branding_dir = Path("uploads") / "branding"
    branding_dir.mkdir(parents=True, exist_ok=True)
    filename = f"logo_{uuid4().hex[:12]}.{ext}"
    (branding_dir / filename).write_bytes(raw)
    base_url = str(request.base_url).rstrip("/")
    return LogoUploadResponse(logo_url=f"{base_url}/uploads/branding/{filename}")


@router.put("/settings/restaurant")
async def put_restaurant(
    body: RestaurantDetails, actor: AdminPrincipal, session: DatabaseSession
) -> RestaurantDetails:
    await _save_setting(session, "restaurant", body)
    return body


@router.put("/settings/payment-methods")
async def put_payment_methods(
    body: PaymentMethods, actor: AdminPrincipal, session: DatabaseSession
) -> PaymentMethods:
    await _save_setting(session, "payment-methods", body)
    return body


@router.put("/settings/modalities")
async def put_modalities(
    body: Modalities, actor: AdminPrincipal, session: DatabaseSession
) -> Modalities:
    await _save_setting(session, "modalities", body)
    return body


@router.put("/settings/areas")
async def put_areas(
    body: AreasConfig, actor: AdminPrincipal, session: DatabaseSession
) -> AreasConfig:
    cleaned: list[RestaurantArea] = []
    seen_names: set[str] = set()
    for idx, area in enumerate(body.items):
        name = area.name.strip()
        if not name:
            raise HTTPException(422, "El nombre del ambiente no puede estar vacío.")
        key = name.casefold()
        if key in seen_names:
            raise HTTPException(422, f"El ambiente '{name}' está duplicado.")
        seen_names.add(key)
        cleaned.append(
            RestaurantArea(
                id=area.id.strip() or f"area-{idx}",
                name=name,
                description=area.description.strip() if area.description else None,
                is_active=area.is_active,
                sort_order=idx,
            )
        )
    if not any(item.is_active for item in cleaned):
        raise HTTPException(422, "Mantén al menos un ambiente activo.")

    previous = await get_setting_or_default(session, "areas", {"items": DEFAULT_AREAS})
    old_by_id = {
        str(item.get("id")): str(item.get("name"))
        for item in previous.get("items", [])
        if item.get("id") and item.get("name")
    }
    for area in cleaned:
        old_name = old_by_id.get(area.id)
        if old_name and old_name != area.name:
            await session.execute(
                update(RestaurantTableModel)
                .where(RestaurantTableModel.area_label == old_name)
                .values(area_label=area.name)
            )

    normalized = AreasConfig(items=cleaned)
    await _save_setting(session, "areas", normalized)
    return normalized


async def _save_setting(session: DatabaseSession, section: Section, body: BaseModel) -> None:
    configuration = body.model_dump(mode="json")
    if "enabled" in configuration:
        configuration["enabled"].sort()
    existing = await session.get(RestaurantSetting, section)
    if existing is None:
        session.add(RestaurantSetting(section=section, configuration=configuration))
        await session.flush()
    else:
        await session.execute(
            update(RestaurantSetting)
            .where(RestaurantSetting.section == section)
            .values(configuration=configuration)
        )


class WorkShift(Base):
    __tablename__ = "staff_work_shifts"
    __table_args__ = {"schema": "public"}  # noqa: RUF012

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("public.users.id", ondelete="RESTRICT"))
    starts_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))


class WorkShiftInput(BaseModel):
    user_id: UUID
    starts_at: AwareDatetime
    ends_at: AwareDatetime


class WorkShiftResponse(WorkShiftInput):
    id: UUID
    collaborator: str


@router.get("/work-shifts")
async def list_work_shifts(
    actor: AdminPrincipal,
    session: DatabaseSession,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    from_at: AwareDatetime | None = None,
    until_at: AwareDatetime | None = None,
) -> list[WorkShiftResponse]:
    statement = select(WorkShift, UserModel.display_name).join(
        UserModel, UserModel.id == WorkShift.user_id
    )
    if from_at is not None:
        statement = statement.where(WorkShift.ends_at > from_at)
    if until_at is not None:
        statement = statement.where(WorkShift.starts_at < until_at)
    rows = await session.execute(
        statement.order_by(WorkShift.starts_at.desc(), WorkShift.id).offset(offset).limit(limit)
    )
    return [_work_shift(shift, name) for shift, name in rows]


@router.post("/work-shifts", status_code=201)
async def create_work_shift(
    body: WorkShiftInput, actor: AdminPrincipal, session: DatabaseSession
) -> WorkShiftResponse:
    return await _save_work_shift(session, body)


@router.put("/work-shifts/{shift_id}")
async def update_work_shift(
    shift_id: UUID, body: WorkShiftInput, actor: AdminPrincipal, session: DatabaseSession
) -> WorkShiftResponse:
    return await _save_work_shift(session, body, shift_id)


@router.delete("/work-shifts/{shift_id}", status_code=204)
async def delete_work_shift(
    shift_id: UUID, actor: AdminPrincipal, session: DatabaseSession
) -> None:
    shift = await session.get(WorkShift, shift_id)
    if shift is None:
        raise HTTPException(404, "No se encontró el turno")
    await session.delete(shift)
    await session.flush()


async def _save_work_shift(
    session: DatabaseSession, body: WorkShiftInput, shift_id: UUID | None = None
) -> WorkShiftResponse:
    if not timedelta(0) < body.ends_at - body.starts_at <= timedelta(days=1):
        raise HTTPException(422, "La jornada debe durar más de cero y hasta 24 horas")
    await session.execute(text("SELECT pg_advisory_xact_lock(101, 1)"))
    name = await session.scalar(
        select(UserModel.display_name).where(
            UserModel.id == body.user_id,
            UserModel.is_active.is_(True),
            select(UserRoleModel.user_id)
            .where(
                UserRoleModel.user_id == body.user_id,
                UserRoleModel.role_code != "CUSTOMER",
            )
            .exists(),
        )
    )
    if name is None:
        raise HTTPException(422, "Selecciona un colaborador activo")
    shift = await session.get(WorkShift, shift_id) if shift_id else WorkShift()
    if shift is None:
        raise HTTPException(404, "No se encontró el turno")
    overlap = select(WorkShift.id).where(
        WorkShift.user_id == body.user_id,
        WorkShift.starts_at < body.ends_at,
        WorkShift.ends_at > body.starts_at,
    )
    if shift_id:
        overlap = overlap.where(WorkShift.id != shift_id)
    if await session.scalar(overlap.limit(1)) is not None:
        raise HTTPException(409, "El colaborador ya tiene un turno que coincide con esta jornada")
    shift.user_id = body.user_id
    shift.starts_at = body.starts_at.astimezone(UTC)
    shift.ends_at = body.ends_at.astimezone(UTC)
    session.add(shift)
    await session.flush()
    return _work_shift(shift, name)


def _work_shift(shift: WorkShift, name: str) -> WorkShiftResponse:
    return WorkShiftResponse(
        id=shift.id,
        user_id=shift.user_id,
        starts_at=shift.starts_at,
        ends_at=shift.ends_at,
        collaborator=name,
    )
