"""REST endpoints for the M01 access slice."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

import requests
from fastapi import APIRouter, HTTPException, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete

from restaurant_app.core.dependencies import AppSettings, DatabaseSession
from restaurant_app.modules.administration.audit_store import record_access
from restaurant_app.modules.m01_access.adapters.inbound.http.dependencies import (
    AdminPrincipal,
    CurrentPrincipal,
    build_password_reset_messenger,
    build_token_provider,
    get_password_hasher,
)
from restaurant_app.modules.m01_access.adapters.inbound.http.schemas import (
    AddressResponse,
    AuthenticationResponse,
    ChangePasswordRequest,
    CreateAddressRequest,
    CreateStaffRequest,
    DniLookupResponse,
    GoogleLoginRequest,
    LoginRequest,
    MessageResponse,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RefreshRequest,
    RegisterRequest,
    RoleAssignmentRequest,
    UpdateAddressRequest,
    UpdateProfileRequest,
    UpdateStaffProfileRequest,
    UpdateUserStatusRequest,
    UserResponse,
)
from restaurant_app.modules.m01_access.adapters.outbound import (
    GoogleIdTokenVerifier,
    SqlAlchemyPasswordResetRepository,
    SqlAlchemySessionRepository,
    SqlAlchemyUserAddressRepository,
    SqlAlchemyUserRepository,
)
from restaurant_app.modules.m01_access.adapters.outbound.models import UserRoleModel
from restaurant_app.modules.m01_access.application.use_cases import (
    AssignUserRole,
    LoginUser,
    LoginWithGoogle,
    RefreshSession,
    RegisterUser,
    RegisterUserCommand,
    RequestPasswordReset,
    ResetPassword,
    RevokeSession,
    StartGuestSession,
)
from restaurant_app.modules.m01_access.domain.entities import RoleCode, SessionKind
from restaurant_app.modules.m01_access.domain.errors import (
    AuthenticationProviderUnavailableError,
    AuthorizationError,
    InvalidCredentialsError,
    UserInactiveError,
    UserNotFoundError,
)

auth_router = APIRouter(prefix="/auth", tags=["M01 access"])
users_router = APIRouter(prefix="/users", tags=["M01 users"])
router = APIRouter()


@auth_router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a customer account",
)
async def register_user(payload: RegisterRequest, session: DatabaseSession) -> UserResponse:
    user = await RegisterUser(SqlAlchemyUserRepository(session), get_password_hasher())(
        RegisterUserCommand(
            display_name=payload.display_name,
            email=payload.email,
            password=payload.password.get_secret_value(),
        )
    )
    return UserResponse.from_domain(user)


@auth_router.post(
    "/login",
    response_model=AuthenticationResponse,
    summary="Authenticate a registered user",
)
async def login_user(
    payload: LoginRequest,
    session: DatabaseSession,
    settings: AppSettings,
) -> AuthenticationResponse | Response:
    try:
        result = await LoginUser(
            SqlAlchemyUserRepository(session),
            SqlAlchemySessionRepository(session),
            get_password_hasher(),
            build_token_provider(settings),
            refresh_ttl=timedelta(days=settings.jwt_refresh_ttl_days),
        )(
            email=payload.email,
            password=payload.password.get_secret_value(),
        )
    except (InvalidCredentialsError, UserInactiveError):
        await record_access(session, action="PASSWORD_LOGIN", actor_id=None, success=False)
        return JSONResponse(status_code=401, content={"detail": "Invalid email or password"}, headers={"WWW-Authenticate": "Bearer"})
    await record_access(session, action="PASSWORD_LOGIN", actor_id=result.user.id if result.user else None, success=True)
    return AuthenticationResponse.from_result(result)


@auth_router.get(
    "/google/config",
    summary="Return public Google OAuth Web Client ID for client apps",
)
async def get_google_auth_config(settings: AppSettings) -> dict[str, object]:
    client_id = (settings.google_oauth_client_id or "").strip()
    return {
        "enabled": bool(client_id),
        "client_id": client_id,
    }


@auth_router.post(
    "/google",
    response_model=AuthenticationResponse,
    summary="Authenticate or register a customer with Google",
)
async def login_with_google(
    payload: GoogleLoginRequest,
    session: DatabaseSession,
    settings: AppSettings,
) -> AuthenticationResponse:
    if settings.google_oauth_client_id is None:
        raise AuthenticationProviderUnavailableError("Google")
    result = await LoginWithGoogle(
        SqlAlchemyUserRepository(session),
        SqlAlchemySessionRepository(session),
        GoogleIdTokenVerifier(client_id=settings.google_oauth_client_id),
        build_token_provider(settings),
        refresh_ttl=timedelta(days=settings.jwt_refresh_ttl_days),
    )(payload.id_token.get_secret_value())
    await record_access(session, action="GOOGLE_LOGIN", actor_id=result.user.id if result.user else None, success=True)
    return AuthenticationResponse.from_result(result)


@auth_router.post(
    "/password-reset/request",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request a password recovery message",
)
async def request_password_reset(
    payload: PasswordResetRequest,
    session: DatabaseSession,
    settings: AppSettings,
) -> MessageResponse:
    await RequestPasswordReset(
        SqlAlchemyUserRepository(session),
        SqlAlchemyPasswordResetRepository(session),
        build_password_reset_messenger(settings),
        token_ttl=timedelta(minutes=settings.password_reset_ttl_minutes),
    )(payload.email)
    return MessageResponse(
        message="If the account exists, KAIRO will send password reset instructions."
    )


@auth_router.post(
    "/password-reset/confirm",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Set a new password with a one-time recovery token",
)
async def reset_password(
    payload: PasswordResetConfirmRequest,
    session: DatabaseSession,
) -> Response:
    await ResetPassword(
        SqlAlchemyUserRepository(session),
        SqlAlchemySessionRepository(session),
        SqlAlchemyPasswordResetRepository(session),
        get_password_hasher(),
    )(
        token=payload.token.get_secret_value(),
        new_password=payload.new_password.get_secret_value(),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@auth_router.post(
    "/guest",
    response_model=AuthenticationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a limited guest session",
)
async def start_guest_session(
    session: DatabaseSession,
    settings: AppSettings,
) -> AuthenticationResponse:
    result = await StartGuestSession(
        SqlAlchemySessionRepository(session),
        build_token_provider(settings),
        session_ttl=timedelta(hours=settings.guest_session_ttl_hours),
    )()
    return AuthenticationResponse.from_result(result)


@auth_router.post(
    "/refresh",
    response_model=AuthenticationResponse,
    summary="Rotate a refresh token",
)
async def refresh_session(
    payload: RefreshRequest,
    session: DatabaseSession,
    settings: AppSettings,
) -> AuthenticationResponse:
    result = await RefreshSession(
        SqlAlchemyUserRepository(session),
        SqlAlchemySessionRepository(session),
        build_token_provider(settings),
    )(payload.refresh_token.get_secret_value())
    return AuthenticationResponse.from_result(result)


@auth_router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current session",
)
async def revoke_session(
    principal: CurrentPrincipal,
    session: DatabaseSession,
) -> Response:
    await RevokeSession(SqlAlchemySessionRepository(session))(principal)
    if principal.user_id is not None:
        await record_access(session, action="LOGOUT", actor_id=principal.user_id, success=True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@users_router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current user profile",
)
async def get_current_user_profile(
    principal: CurrentPrincipal,
    session: DatabaseSession,
) -> UserResponse:
    if principal.kind is not SessionKind.USER or principal.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest sessions do not have a registered profile",
        )
    user = await SqlAlchemyUserRepository(session).find_by_id(principal.user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    return UserResponse.from_domain(user)


def _format_sunat_dni_name(raw: str) -> str:
    cleaned = " ".join(raw.strip().split())
    if "," in cleaned:
        last_names, first_names = cleaned.split(",", 1)
        ordered = f"{first_names.strip()} {last_names.strip()}".strip()
    else:
        ordered = cleaned
    return " ".join(part.capitalize() for part in ordered.split())


@users_router.get(
    "/lookup-dni/{dni}",
    response_model=DniLookupResponse,
    summary="Lookup full name by Peruvian DNI using free SUNAT endpoint",
)
async def lookup_dni(
    dni: str,
    principal: CurrentPrincipal,
) -> DniLookupResponse:
    if principal.kind is not SessionKind.USER or principal.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Debes iniciar sesión para consultar DNI",
        )
    digits = re.sub(r"\D", "", dni)
    if len(digits) != 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="El DNI debe tener exactamente 8 dígitos.",
        )

    url = (
        "https://ww1.sunat.gob.pe/ol-ti-itfisdenreg/itfisdenreg.htm"
        f"?accion=obtenerDatosDni&numDocumento={digits}"
    )
    try:
        resp = await asyncio.to_thread(
            requests.get,
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=8,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="No se pudo consultar SUNAT en este momento. Intenta nuevamente.",
        ) from exc

    entries = data.get("lista") if isinstance(data, dict) else None
    raw_name = ""
    if isinstance(entries, list) and entries and isinstance(entries[0], dict):
        raw_name = str(entries[0].get("nombresapellidos") or "").strip()

    if not raw_name:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No se encontraron datos para el DNI {digits}.",
        )

    return DniLookupResponse(
        dni=digits,
        full_name=_format_sunat_dni_name(raw_name),
        raw_name=raw_name,
    )


@users_router.patch(
    "/me/profile",
    response_model=UserResponse,
    summary="Update current user profile (DNI, age, phone, labor details, addresses, cards)",
)
async def update_current_user_profile(
    payload: UpdateProfileRequest,
    principal: CurrentPrincipal,
    session: DatabaseSession,
) -> UserResponse:
    if principal.kind is not SessionKind.USER or principal.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest sessions cannot modify profile",
        )

    saved_cards_data = (
        [card.model_dump() for card in payload.saved_cards]
        if payload.saved_cards is not None
        else None
    )
    saved_addresses_data = (
        [addr.model_dump() for addr in payload.saved_addresses]
        if payload.saved_addresses is not None
        else None
    )

    user = await SqlAlchemyUserRepository(session).update_profile(
        principal.user_id,
        display_name=payload.display_name.strip() if payload.display_name else None,
        document_number=payload.document_number.strip() if payload.document_number else None,
        age=payload.age,
        phone=payload.phone.strip() if payload.phone else None,
        address=payload.address.strip() if payload.address else None,
        emergency_contact_name=(
            payload.emergency_contact_name.strip() if payload.emergency_contact_name else None
        ),
        emergency_contact_phone=(
            payload.emergency_contact_phone.strip() if payload.emergency_contact_phone else None
        ),
        position_title=payload.position_title.strip() if payload.position_title else None,
        hire_date=payload.hire_date.strip() if payload.hire_date else None,
        staff_notes=payload.staff_notes.strip() if payload.staff_notes else None,
        avatar_url=payload.avatar_url,
        saved_cards=saved_cards_data,
        saved_addresses=saved_addresses_data,
    )
    return UserResponse.from_domain(user)


@users_router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_current_password(
    payload: ChangePasswordRequest, principal: CurrentPrincipal, session: DatabaseSession
) -> Response:
    if principal.user_id is None:
        raise AuthorizationError("Debes iniciar sesión para cambiar la contraseña")
    users = SqlAlchemyUserRepository(session)
    hasher = get_password_hasher()
    current = await users.lock_password_hash(principal.user_id)
    if current is None or not hasher.verify(payload.current_password.get_secret_value(), current):
        raise InvalidCredentialsError
    await users.update_password(principal.user_id, password_hash=hasher.hash(payload.new_password.get_secret_value()))
    await SqlAlchemySessionRepository(session).revoke_all_for_user(principal.user_id, revoked_at=datetime.now(UTC))
    await record_access(session, action="PASSWORD_CHANGED", actor_id=principal.user_id, success=True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@users_router.patch("/{user_id}/profile", response_model=UserResponse)
async def update_staff_profile(
    user_id: UUID, payload: UpdateStaffProfileRequest, actor: AdminPrincipal, session: DatabaseSession
) -> UserResponse:
    users = SqlAlchemyUserRepository(session)
    target = await users.find_by_id(user_id)
    if target is None or not any(role != RoleCode.CUSTOMER for role in target.roles):
        raise UserNotFoundError(str(user_id))
    if RoleCode.SUPER_ADMIN in target.roles and not actor.is_super_admin:
        raise AuthorizationError("No puedes modificar esta cuenta")
    updated = await users.update_profile(
        user_id,
        display_name=payload.display_name.strip(),
        document_number=payload.document_number.strip() if payload.document_number else None,
        age=payload.age,
        phone=payload.phone.strip() if payload.phone else None,
        address=payload.address.strip() if payload.address else None,
        emergency_contact_name=(
            payload.emergency_contact_name.strip() if payload.emergency_contact_name else None
        ),
        emergency_contact_phone=(
            payload.emergency_contact_phone.strip() if payload.emergency_contact_phone else None
        ),
        position_title=payload.position_title.strip() if payload.position_title else None,
        hire_date=payload.hire_date.strip() if payload.hire_date else None,
        staff_notes=payload.staff_notes.strip() if payload.staff_notes else None,
    )
    return UserResponse.from_domain(updated)


@users_router.get(
    "",
    response_model=list[UserResponse],
    summary="List staff members",
)
async def list_users(
    actor: AdminPrincipal,
    session: DatabaseSession,
    role: RoleCode | None = None,
    staff_only: bool = True,
) -> list[UserResponse]:
    users = await SqlAlchemyUserRepository(session).list_users(role=role, staff_only=staff_only)
    return [UserResponse.from_domain(u) for u in users]


@users_router.post(
    "",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new staff or user account",
)
async def create_staff_user(
    payload: CreateStaffRequest,
    actor: AdminPrincipal,
    session: DatabaseSession,
) -> UserResponse:
    if payload.role == RoleCode.SUPER_ADMIN and not actor.is_super_admin:
        raise AuthorizationError("Solo un superadministrador puede crear otro superadministrador")
    hasher = get_password_hasher()
    password_hash = hasher.hash(payload.password.get_secret_value())
    user = await SqlAlchemyUserRepository(session).create_staff(
        display_name=payload.display_name.strip(),
        document_number=payload.document_number.strip(),
        age=payload.age,
        email=payload.email,
        password_hash=password_hash,
        role=payload.role,
        phone=payload.phone.strip() if payload.phone else None,
        address=payload.address.strip() if payload.address else None,
        emergency_contact_name=(
            payload.emergency_contact_name.strip() if payload.emergency_contact_name else None
        ),
        emergency_contact_phone=(
            payload.emergency_contact_phone.strip() if payload.emergency_contact_phone else None
        ),
        position_title=payload.position_title.strip() if payload.position_title else None,
        hire_date=payload.hire_date.strip() if payload.hire_date else None,
        staff_notes=payload.staff_notes.strip() if payload.staff_notes else None,
    )
    return UserResponse.from_domain(user)


@users_router.patch(
    "/{user_id}/status",
    response_model=UserResponse,
    summary="Update user active status",
)
async def update_user_status(
    user_id: UUID,
    payload: UpdateUserStatusRequest,
    actor: AdminPrincipal,
    session: DatabaseSession,
) -> UserResponse:
    users = SqlAlchemyUserRepository(session)
    target = await users.find_by_id(user_id)
    if target is None:
        raise UserNotFoundError(str(user_id))
    if actor.user_id == user_id or (RoleCode.SUPER_ADMIN in target.roles and not actor.is_super_admin):
        raise AuthorizationError("No puedes cambiar el estado de esta cuenta")
    user = await SqlAlchemyUserRepository(session).set_active_status(
        user_id=user_id,
        is_active=payload.is_active,
    )
    if not payload.is_active:
        await SqlAlchemySessionRepository(session).revoke_all_for_user(
            user_id, revoked_at=datetime.now(UTC)
        )
    return UserResponse.from_domain(user)


class AdminResetPasswordRequest(BaseModel):
    new_password: SecretStr = Field(min_length=8, max_length=128)


@users_router.post(
    "/{user_id}/reset-password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Admin resets a staff member password and revokes active sessions",
)
async def admin_reset_password(
    user_id: UUID,
    payload: AdminResetPasswordRequest,
    actor: AdminPrincipal,
    session: DatabaseSession,
) -> Response:
    users = SqlAlchemyUserRepository(session)
    target = await users.find_by_id(user_id)
    if target is None or not any(role != RoleCode.CUSTOMER for role in target.roles):
        raise UserNotFoundError(str(user_id))
    if RoleCode.SUPER_ADMIN in target.roles and not actor.is_super_admin:
        raise AuthorizationError("No puedes restablecer la contraseña de esta cuenta")
    password_hash = get_password_hasher().hash(payload.new_password.get_secret_value())
    await users.update_password_hash(user_id, password_hash)
    await SqlAlchemySessionRepository(session).revoke_all_for_user(
        user_id, revoked_at=datetime.now(UTC)
    )
    await record_access(
        session,
        action="PASSWORD_RESET",
        actor_id=actor.user_id,
        success=True,
        resource_id=str(user_id),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@users_router.post(
    "/{user_id}/roles",
    response_model=UserResponse,
    summary="Assign one cumulative role",
)
async def assign_user_role(
    user_id: UUID,
    payload: RoleAssignmentRequest,
    actor: AdminPrincipal,
    session: DatabaseSession,
) -> UserResponse:
    user = await AssignUserRole(SqlAlchemyUserRepository(session))(
        actor=actor,
        user_id=user_id,
        role=payload.role,
    )
    return UserResponse.from_domain(user)


@users_router.delete(
    "/{user_id}/roles/{role_code}",
    response_model=UserResponse,
    summary="Revoke one role from a staff member",
)
async def revoke_user_role(
    user_id: UUID,
    role_code: RoleCode,
    actor: AdminPrincipal,
    session: DatabaseSession,
) -> UserResponse:
    users = SqlAlchemyUserRepository(session)
    target = await users.find_by_id(user_id)
    if target is None:
        raise UserNotFoundError(str(user_id))
    if role_code == RoleCode.SUPER_ADMIN and not actor.is_super_admin:
        raise AuthorizationError("Solo un superadministrador puede revocar ese rol")
    if RoleCode.SUPER_ADMIN in target.roles and not actor.is_super_admin:
        raise AuthorizationError("No puedes modificar los roles de esta cuenta")
    if actor.user_id == user_id and role_code in {RoleCode.ADMIN, RoleCode.SUPER_ADMIN}:
        raise AuthorizationError("No puedes revocarte tu propio rol de administrador")
    if role_code not in target.roles:
        return UserResponse.from_domain(target)
    remaining_staff_roles = {
        r for r in target.roles if r != role_code and r != RoleCode.CUSTOMER
    }
    if not remaining_staff_roles:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El colaborador debe mantener al menos un rol operativo.",
        )
    await session.execute(
        delete(UserRoleModel).where(
            UserRoleModel.user_id == user_id,
            UserRoleModel.role_code == role_code.value,
        )
    )
    await session.flush()
    updated = await users.find_by_id(user_id)
    assert updated is not None
    return UserResponse.from_domain(updated)


@users_router.get(
    "/me/addresses",
    response_model=list[AddressResponse],
    summary="List saved delivery addresses for current user",
)
async def list_user_addresses(
    principal: CurrentPrincipal,
    session: DatabaseSession,
) -> list[AddressResponse]:
    if principal.kind is not SessionKind.USER or principal.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest sessions do not have saved addresses",
        )
    repo = SqlAlchemyUserAddressRepository(session)
    entities = await repo.list_by_user(principal.user_id)
    return [
        AddressResponse(
            id=addr.id,
            user_id=addr.user_id,
            label=addr.label,
            address=addr.address,
            department=addr.department,
            reference=addr.reference,
            delivery_instructions=addr.delivery_instructions,
            recipient_phone=addr.recipient_phone,
            latitude=float(addr.latitude),
            longitude=float(addr.longitude),
            is_default=addr.is_default,
            created_at=addr.created_at,
            updated_at=addr.updated_at,
        )
        for addr in entities
    ]


@users_router.post(
    "/me/addresses",
    response_model=AddressResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new saved delivery address",
)
async def create_user_address(
    payload: CreateAddressRequest,
    principal: CurrentPrincipal,
    session: DatabaseSession,
) -> AddressResponse:
    if principal.kind is not SessionKind.USER or principal.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest sessions cannot save addresses",
        )
    repo = SqlAlchemyUserAddressRepository(session)
    entity = await repo.create(
        user_id=principal.user_id,
        label=payload.label,
        address=payload.address,
        latitude=payload.latitude,
        longitude=payload.longitude,
        department=payload.department,
        reference=payload.reference,
        delivery_instructions=payload.delivery_instructions,
        recipient_phone=payload.recipient_phone,
        is_default=payload.is_default,
    )
    return AddressResponse(
        id=entity.id,
        user_id=entity.user_id,
        label=entity.label,
        address=entity.address,
        department=entity.department,
        reference=entity.reference,
        delivery_instructions=entity.delivery_instructions,
        recipient_phone=entity.recipient_phone,
        latitude=float(entity.latitude),
        longitude=float(entity.longitude),
        is_default=entity.is_default,
        created_at=entity.created_at,
        updated_at=entity.updated_at,
    )


@users_router.put(
    "/me/addresses/{address_id}",
    response_model=AddressResponse,
    summary="Update an existing delivery address",
)
async def update_user_address(
    address_id: UUID,
    payload: UpdateAddressRequest,
    principal: CurrentPrincipal,
    session: DatabaseSession,
) -> AddressResponse:
    if principal.kind is not SessionKind.USER or principal.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest sessions cannot modify addresses",
        )
    repo = SqlAlchemyUserAddressRepository(session)
    entity = await repo.update(
        address_id=address_id,
        user_id=principal.user_id,
        label=payload.label,
        address=payload.address,
        department=payload.department,
        reference=payload.reference,
        delivery_instructions=payload.delivery_instructions,
        recipient_phone=payload.recipient_phone,
        latitude=payload.latitude,
        longitude=payload.longitude,
        is_default=payload.is_default,
    )
    if entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Address not found",
        )
    return AddressResponse(
        id=entity.id,
        user_id=entity.user_id,
        label=entity.label,
        address=entity.address,
        department=entity.department,
        reference=entity.reference,
        delivery_instructions=entity.delivery_instructions,
        recipient_phone=entity.recipient_phone,
        latitude=float(entity.latitude),
        longitude=float(entity.longitude),
        is_default=entity.is_default,
        created_at=entity.created_at,
        updated_at=entity.updated_at,
    )


@users_router.delete(
    "/me/addresses/{address_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a saved delivery address",
)
async def delete_user_address(
    address_id: UUID,
    principal: CurrentPrincipal,
    session: DatabaseSession,
) -> Response:
    if principal.kind is not SessionKind.USER or principal.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest sessions cannot delete addresses",
        )
    repo = SqlAlchemyUserAddressRepository(session)
    deleted = await repo.delete(address_id=address_id, user_id=principal.user_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Address not found",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@users_router.post(
    "/me/addresses/{address_id}/set-default",
    response_model=AddressResponse,
    summary="Mark an address as default delivery destination",
)
async def set_default_user_address(
    address_id: UUID,
    principal: CurrentPrincipal,
    session: DatabaseSession,
) -> AddressResponse:
    if principal.kind is not SessionKind.USER or principal.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest sessions cannot set default address",
        )
    repo = SqlAlchemyUserAddressRepository(session)
    entity = await repo.set_default(address_id=address_id, user_id=principal.user_id)
    if entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Address not found",
        )
    return AddressResponse(
        id=entity.id,
        user_id=entity.user_id,
        label=entity.label,
        address=entity.address,
        department=entity.department,
        reference=entity.reference,
        delivery_instructions=entity.delivery_instructions,
        recipient_phone=entity.recipient_phone,
        latitude=float(entity.latitude),
        longitude=float(entity.longitude),
        is_default=entity.is_default,
        created_at=entity.created_at,
        updated_at=entity.updated_at,
    )


router.include_router(auth_router)
router.include_router(users_router)
