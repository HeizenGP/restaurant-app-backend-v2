"""SQLAlchemy Async persistence adapters for M01."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from restaurant_app.modules.m01_access.adapters.outbound.models import (
    AuthSessionModel,
    PasswordResetTokenModel,
    UserModel,
    UserRoleModel,
)
from restaurant_app.modules.m01_access.domain.entities import (
    AuthSession,
    RoleCode,
    SessionKind,
    User,
)
from restaurant_app.modules.m01_access.domain.errors import (
    EmailAlreadyRegisteredError,
    RoleAlreadyAssignedError,
    UserNotFoundError,
)


async def read_user_display_names(session: AsyncSession, user_ids: set[UUID]) -> dict[UUID, str]:
    if not user_ids:
        return {}
    rows = await session.execute(
        select(UserModel.id, UserModel.display_name).where(UserModel.id.in_(user_ids))
    )
    return dict(rows.all())


class SqlAlchemyUserRepository:
    """Persist users and cumulative roles within the caller-owned transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _to_user(model: UserModel, roles: frozenset[RoleCode]) -> User:
        return User(
            id=model.id,
            display_name=model.display_name,
            email=model.email,
            is_active=model.is_active,
            roles=roles,
            created_at=model.created_at,
            phone=model.phone,
            document_number=model.document_number,
            age=model.age,
            address=model.address,
            emergency_contact_name=model.emergency_contact_name,
            emergency_contact_phone=model.emergency_contact_phone,
            position_title=model.position_title,
            hire_date=model.hire_date,
            staff_notes=model.staff_notes,
            avatar_url=model.avatar_url,
            saved_cards=tuple(model.saved_cards or []),
            saved_addresses=tuple(model.saved_addresses or []),
        )

    async def _find_rows(
        self,
        criterion: ColumnElement[bool],
    ) -> list[tuple[UserModel, str | None]]:
        statement = (
            select(UserModel, UserRoleModel.role_code)
            .outerjoin(UserRoleModel, UserRoleModel.user_id == UserModel.id)
            .where(criterion)
            .order_by(UserRoleModel.role_code)
        )
        return [
            (model, role_code)
            for model, role_code in (await self._session.execute(statement)).all()
        ]

    def _map_rows(self, rows: list[tuple[UserModel, str | None]]) -> User | None:
        if not rows:
            return None
        model = rows[0][0]
        roles = frozenset(RoleCode(code) for _, code in rows if code is not None)
        return self._to_user(model, roles)

    async def find_by_email_with_hash(self, email: str) -> tuple[User, str | None] | None:
        rows = await self._find_rows(func.lower(UserModel.email) == email.casefold())
        user = self._map_rows(rows)
        if user is None:
            return None
        return user, rows[0][0].password_hash

    async def find_by_google_subject(self, subject: str) -> User | None:
        return self._map_rows(await self._find_rows(UserModel.google_subject == subject))

    async def find_by_id(self, user_id: UUID) -> User | None:
        return self._map_rows(await self._find_rows(UserModel.id == user_id))

    async def create(
        self,
        *,
        display_name: str,
        email: str,
        password_hash: str,
    ) -> User:
        model = UserModel(
            display_name=display_name,
            email=email,
            password_hash=password_hash,
        )
        self._session.add(model)
        try:
            await self._session.flush()
            self._session.add(UserRoleModel(user_id=model.id, role_code=RoleCode.CUSTOMER.value))
            await self._session.flush()
        except IntegrityError as error:
            raise EmailAlreadyRegisteredError(email) from error

        user = await self.find_by_id(model.id)
        if user is None:  # pragma: no cover - database returned an inserted row above
            raise RuntimeError("created user could not be reloaded")
        return user

    async def create_from_google(
        self,
        *,
        display_name: str,
        email: str,
        google_subject: str,
        avatar_url: str | None,
    ) -> User:
        model = UserModel(
            display_name=display_name,
            email=email,
            password_hash=None,
            google_subject=google_subject,
            avatar_url=avatar_url,
        )
        self._session.add(model)
        try:
            await self._session.flush()
            self._session.add(UserRoleModel(user_id=model.id, role_code=RoleCode.CUSTOMER.value))
            await self._session.flush()
        except IntegrityError as error:
            raise EmailAlreadyRegisteredError(email) from error
        user = await self.find_by_id(model.id)
        if user is None:  # pragma: no cover
            raise RuntimeError("created Google user could not be reloaded")
        return user

    async def lock_password_hash(self, user_id: UUID) -> str | None:
        return await self._session.scalar(
            select(UserModel.password_hash).where(UserModel.id == user_id).with_for_update()
        )

    async def update_password(self, user_id: UUID, *, password_hash: str) -> None:
        result = await self._session.execute(
            update(UserModel)
            .where(UserModel.id == user_id)
            .values(password_hash=password_hash)
            .returning(UserModel.id)
        )
        if result.scalar_one_or_none() is None:
            raise UserNotFoundError(str(user_id))
        await self._session.flush()

    async def assign_role(self, user_id: UUID, role_code: RoleCode) -> User:
        self._session.add(UserRoleModel(user_id=user_id, role_code=role_code.value))
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise RoleAlreadyAssignedError(str(user_id), role_code.value) from error

        user = await self.find_by_id(user_id)
        if user is None:  # pragma: no cover - caller verifies existence first
            raise RuntimeError("role target disappeared")
        return user

    async def update_profile(
        self,
        user_id: UUID,
        *,
        display_name: str | None = None,
        phone: str | None = None,
        document_number: str | None = None,
        age: int | None = None,
        address: str | None = None,
        emergency_contact_name: str | None = None,
        emergency_contact_phone: str | None = None,
        position_title: str | None = None,
        hire_date: str | None = None,
        staff_notes: str | None = None,
        avatar_url: str | None = None,
        saved_cards: list[dict[str, Any]] | None = None,
        saved_addresses: list[dict[str, Any]] | None = None,
    ) -> User:
        values: dict[str, object] = {}
        if display_name is not None:
            values["display_name"] = display_name
        if phone is not None:
            values["phone"] = phone
        if document_number is not None:
            values["document_number"] = document_number
        if age is not None:
            values["age"] = age
        if address is not None:
            values["address"] = address
        if emergency_contact_name is not None:
            values["emergency_contact_name"] = emergency_contact_name
        if emergency_contact_phone is not None:
            values["emergency_contact_phone"] = emergency_contact_phone
        if position_title is not None:
            values["position_title"] = position_title
        if hire_date is not None:
            values["hire_date"] = hire_date
        if staff_notes is not None:
            values["staff_notes"] = staff_notes
        if avatar_url is not None:
            values["avatar_url"] = avatar_url
        if saved_cards is not None:
            values["saved_cards"] = saved_cards
        if saved_addresses is not None:
            values["saved_addresses"] = saved_addresses

        if values:
            await self._session.execute(
                update(UserModel).where(UserModel.id == user_id).values(**values)
            )
            await self._session.flush()

        user = await self.find_by_id(user_id)
        if user is None:
            raise UserNotFoundError(str(user_id))
        return user

    async def list_users(self, role: RoleCode | None = None, staff_only: bool = True) -> list[User]:
        statement = (
            select(UserModel, UserRoleModel.role_code)
            .outerjoin(UserRoleModel, UserRoleModel.user_id == UserModel.id)
            .order_by(UserModel.created_at.desc(), UserRoleModel.role_code)
        )
        rows = (await self._session.execute(statement)).all()
        user_roles: dict[UUID, list[RoleCode]] = {}
        user_models: dict[UUID, UserModel] = {}
        for model, role_code in rows:
            if model.id not in user_models:
                user_models[model.id] = model
                user_roles[model.id] = []
            if role_code is not None:
                user_roles[model.id].append(RoleCode(role_code))

        users: list[User] = []
        for uid, model in user_models.items():
            roles = frozenset(user_roles[uid])
            if staff_only and not any(r != RoleCode.CUSTOMER for r in roles):
                continue
            if role is not None and role not in roles:
                continue
            users.append(self._to_user(model, roles))
        return users

    async def create_staff(
        self,
        *,
        display_name: str,
        email: str,
        password_hash: str,
        role: RoleCode,
        document_number: str | None = None,
        age: int | None = None,
        phone: str | None = None,
        address: str | None = None,
        emergency_contact_name: str | None = None,
        emergency_contact_phone: str | None = None,
        position_title: str | None = None,
        hire_date: str | None = None,
        staff_notes: str | None = None,
    ) -> User:
        model = UserModel(
            display_name=display_name,
            email=email,
            password_hash=password_hash,
            document_number=document_number,
            age=age,
            phone=phone,
            address=address,
            emergency_contact_name=emergency_contact_name,
            emergency_contact_phone=emergency_contact_phone,
            position_title=position_title,
            hire_date=hire_date,
            staff_notes=staff_notes,
        )
        self._session.add(model)
        try:
            await self._session.flush()
            self._session.add(UserRoleModel(user_id=model.id, role_code=role.value))
            await self._session.flush()
        except IntegrityError as error:
            raise EmailAlreadyRegisteredError(email) from error
        user = await self.find_by_id(model.id)
        if user is None:
            raise RuntimeError("created staff user could not be reloaded")
        return user

    async def set_active_status(self, user_id: UUID, is_active: bool) -> User:
        result = await self._session.execute(
            update(UserModel)
            .where(UserModel.id == user_id)
            .values(is_active=is_active)
            .returning(UserModel.id)
        )
        if result.scalar_one_or_none() is None:
            raise UserNotFoundError(str(user_id))
        await self._session.flush()
        user = await self.find_by_id(user_id)
        if user is None:
            raise UserNotFoundError(str(user_id))
        return user


class SqlAlchemySessionRepository:
    """Persist revocable USER/GUEST sessions and one-time refresh digests."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _to_session(model: AuthSessionModel) -> AuthSession:
        return AuthSession(
            id=model.id,
            kind=SessionKind(model.kind),
            user_id=model.user_id,
            renewal_token_hash=model.renewal_token_hash,
            created_at=model.created_at,
            expires_at=model.expires_at,
            revoked_at=model.revoked_at,
        )

    async def create_user_session(
        self,
        *,
        session_id: UUID,
        user_id: UUID,
        renewal_token_hash: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> AuthSession:
        model = AuthSessionModel(
            id=session_id,
            kind=SessionKind.USER.value,
            user_id=user_id,
            renewal_token_hash=renewal_token_hash,
            created_at=created_at,
            expires_at=expires_at,
        )
        self._session.add(model)
        await self._session.flush()
        return self._to_session(model)

    async def create_guest_session(
        self,
        *,
        session_id: UUID,
        created_at: datetime,
        expires_at: datetime,
    ) -> AuthSession:
        model = AuthSessionModel(
            id=session_id,
            kind=SessionKind.GUEST.value,
            user_id=None,
            renewal_token_hash=None,
            created_at=created_at,
            expires_at=expires_at,
        )
        self._session.add(model)
        await self._session.flush()
        return self._to_session(model)

    async def find_by_id(self, session_id: UUID) -> AuthSession | None:
        model = await self._session.get(AuthSessionModel, session_id)
        return None if model is None else self._to_session(model)

    async def rotate_renewal_token(
        self,
        *,
        session_id: UUID,
        expected_hash: str,
        replacement_hash: str,
    ) -> bool:
        statement = (
            update(AuthSessionModel)
            .where(
                AuthSessionModel.id == session_id,
                AuthSessionModel.renewal_token_hash == expected_hash,
                AuthSessionModel.revoked_at.is_(None),
            )
            .values(renewal_token_hash=replacement_hash)
            .returning(AuthSessionModel.id)
        )
        return (await self._session.execute(statement)).scalar_one_or_none() is not None

    async def revoke(self, session_id: UUID, *, revoked_at: datetime) -> bool:
        statement = (
            update(AuthSessionModel)
            .where(AuthSessionModel.id == session_id, AuthSessionModel.revoked_at.is_(None))
            .values(revoked_at=revoked_at)
            .returning(AuthSessionModel.id)
        )
        return (await self._session.execute(statement)).scalar_one_or_none() is not None

    async def revoke_all_for_user(self, user_id: UUID, *, revoked_at: datetime) -> int:
        result = await self._session.execute(
            update(AuthSessionModel)
            .where(
                AuthSessionModel.user_id == user_id,
                AuthSessionModel.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        return result.rowcount or 0  # type: ignore[attr-defined]


class SqlAlchemyPasswordResetRepository:
    """Store only recovery-token digests and consume them atomically."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace_active_token(
        self,
        *,
        user_id: UUID,
        token_hash: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> None:
        await self._session.execute(
            delete(PasswordResetTokenModel).where(PasswordResetTokenModel.user_id == user_id)
        )
        self._session.add(
            PasswordResetTokenModel(
                user_id=user_id,
                token_hash=token_hash,
                created_at=created_at,
                expires_at=expires_at,
            )
        )
        await self._session.flush()

    async def consume(self, *, token_hash: str, now: datetime) -> UUID | None:
        statement = (
            update(PasswordResetTokenModel)
            .where(
                PasswordResetTokenModel.token_hash == token_hash,
                PasswordResetTokenModel.used_at.is_(None),
                PasswordResetTokenModel.expires_at > now,
            )
            .values(used_at=now)
            .returning(PasswordResetTokenModel.user_id)
        )
        return (await self._session.execute(statement)).scalar_one_or_none()
