"""SQLAlchemy Async implementation of M02 catalog and stock persistence."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from restaurant_app.modules.m01_access.adapters.outbound.models import UserModel
from restaurant_app.modules.m02_catalog_stock.adapters.outbound.models import (
    CategoryModel,
    ProductModel,
    StockCountSessionModel,
    StockMovementModel,
)
from restaurant_app.modules.m02_catalog_stock.domain.entities import Category, Product
from restaurant_app.modules.m02_catalog_stock.domain.errors import (
    CategoryNameConflictError,
    CategoryNotFoundError,
    InvalidCatalogValueError,
    ProductNotFoundError,
    StaleStockQuantityError,
)


class SqlAlchemyCatalogRepository:
    """Use the request-owned transaction for all writes, including stock audit rows."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _category(model: CategoryModel) -> Category:
        return Category(
            id=model.id, name=model.name, is_active=model.is_active, sort_order=model.sort_order
        )

    @staticmethod
    def _product(model: ProductModel) -> Product:
        return Product(
            id=model.id,
            category_id=model.category_id,
            name=model.name,
            price=model.price,
            stock_qty=model.stock_qty,
            minimum_stock=model.minimum_stock,
            is_available=model.is_available,
            requires_kitchen=model.requires_kitchen,
            image_url=model.image_url,
            description=model.description,
        )

    async def list_categories(self, *, active_only: bool = True) -> list[Category]:
        statement = select(CategoryModel).order_by(
            CategoryModel.sort_order, CategoryModel.name, CategoryModel.id
        )
        if active_only:
            statement = statement.where(CategoryModel.is_active.is_(True))
        return [self._category(row) for row in (await self._session.scalars(statement)).all()]

    async def get_category(self, category_id: UUID) -> Category | None:
        model = await self._session.get(CategoryModel, category_id)
        return None if model is None else self._category(model)

    async def _check_category_name(self, name: str, *, omit_id: UUID | None = None) -> None:
        await self._session.execute(text("SELECT pg_advisory_xact_lock(202, 1)"))
        duplicate = select(CategoryModel.id).where(
            func.lower(CategoryModel.name) == func.lower(name)
        )
        if omit_id is not None:
            duplicate = duplicate.where(CategoryModel.id != omit_id)
        if await self._session.scalar(duplicate.limit(1)) is not None:
            raise CategoryNameConflictError

    async def update_category_settings(
        self, category_id: UUID, *, is_active: bool, sort_order: int
    ) -> Category:
        model = await self._session.get(CategoryModel, category_id)
        if model is None:
            raise CategoryNotFoundError
        model.is_active = is_active
        model.sort_order = sort_order
        await self._session.flush()
        return self._category(model)

    async def create_category(self, name: str) -> Category:
        await self._check_category_name(name)
        model = CategoryModel(name=name)
        self._session.add(model)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise CategoryNameConflictError from error
        return self._category(model)

    async def rename_category(self, category_id: UUID, name: str) -> Category:
        model = await self._session.get(CategoryModel, category_id)
        if model is None:
            raise CategoryNotFoundError
        await self._check_category_name(name, omit_id=category_id)
        model.name = name
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise CategoryNameConflictError from error
        return self._category(model)

    async def list_products(self, category_id: UUID) -> list[Product]:
        statement = (
            select(ProductModel)
            .join(CategoryModel, CategoryModel.id == ProductModel.category_id)
            .where(ProductModel.category_id == category_id, CategoryModel.is_active.is_(True))
            .order_by(ProductModel.name, ProductModel.id)
        )
        return [self._product(row) for row in (await self._session.scalars(statement)).all()]

    async def list_all_products(self, *, active_only: bool = True) -> list[Product]:
        statement = select(ProductModel).order_by(ProductModel.name, ProductModel.id)
        if active_only:
            statement = statement.join(
                CategoryModel, CategoryModel.id == ProductModel.category_id
            ).where(CategoryModel.is_active.is_(True))
        return [self._product(row) for row in (await self._session.scalars(statement)).all()]

    async def list_stock_movements(
        self,
        limit: int = 100,
        *,
        offset: int = 0,
        product_id: UUID | None = None,
        kind: str | None = None,
        recorded_from: datetime | None = None,
        recorded_before: datetime | None = None,
    ) -> list[dict[str, object]]:
        statement = (
            select(StockMovementModel, ProductModel.name, UserModel.display_name)
            .join(ProductModel, ProductModel.id == StockMovementModel.product_id)
            .join(UserModel, UserModel.id == StockMovementModel.actor_user_id)
            .order_by(StockMovementModel.recorded_at.desc(), StockMovementModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        if product_id is not None:
            statement = statement.where(StockMovementModel.product_id == product_id)
        if kind is not None:
            statement = statement.where(StockMovementModel.kind == kind)
        if recorded_from is not None:
            statement = statement.where(StockMovementModel.recorded_at >= recorded_from)
        if recorded_before is not None:
            statement = statement.where(StockMovementModel.recorded_at < recorded_before)
        rows = (await self._session.execute(statement)).all()
        return [
            {
                "id": str(m.id),
                "product_id": str(m.product_id),
                "product_name": name,
                "kind": m.kind,
                "quantity_delta": m.quantity_delta,
                "quantity_before": (
                    m.quantity_after - m.quantity_delta if m.quantity_after is not None else None
                ),
                "quantity_after": m.quantity_after,
                "reason": m.reason,
                "actor_name": actor_name,
                "recorded_at": m.recorded_at.isoformat(),
                "actor_user_id": str(m.actor_user_id) if m.actor_user_id else None,
            }
            for m, name, actor_name in rows
        ]

    async def get_product(self, product_id: UUID) -> Product | None:
        model = await self._session.get(ProductModel, product_id)
        return None if model is None else self._product(model)

    async def create_product(
        self,
        *,
        category_id: UUID,
        name: str,
        price: Decimal,
        image_url: str | None = None,
        description: str | None = None,
        requires_kitchen: bool | None = None,
    ) -> Product:
        model = ProductModel(
            category_id=category_id,
            name=name,
            price=price,
            image_url=image_url,
            description=description,
            requires_kitchen=requires_kitchen if requires_kitchen is not None else True,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return self._product(model)

    async def update_product(
        self,
        product_id: UUID,
        *,
        category_id: UUID | None = None,
        name: str | None = None,
        price: Decimal | None = None,
        image_url: str | None = None,
        description: str | None = None,
        requires_kitchen: bool | None = None,
    ) -> Product:
        model = await self._session.get(ProductModel, product_id)
        if model is None:
            raise ProductNotFoundError
        if category_id is not None:
            model.category_id = category_id
        if name is not None:
            model.name = name
        if price is not None:
            model.price = price
        if image_url is not None:
            model.image_url = image_url
        if description is not None:
            model.description = description
        if requires_kitchen is not None:
            model.requires_kitchen = requires_kitchen
        await self._session.flush()
        return self._product(model)

    async def _lock_count_session(
        self, session_id: UUID, actor_id: UUID
    ) -> StockCountSessionModel:
        await self._session.execute(
            insert(StockCountSessionModel)
            .values(id=session_id, actor_id=actor_id)
            .on_conflict_do_nothing(index_elements=[StockCountSessionModel.id])
        )
        result = await self._session.scalars(
            select(StockCountSessionModel)
            .where(StockCountSessionModel.id == session_id)
            .with_for_update()
        )
        count = result.one()
        if count.actor_id != actor_id:
            raise StaleStockQuantityError("El conteo pertenece a otro usuario.")
        return count

    @staticmethod
    def _count_result(count: StockCountSessionModel) -> dict[str, object]:
        return {
            "id": count.id,
            "actor_name": count.actor_name,
            "finished_at": count.finished_at,
            "entries": count.entries,
        }

    async def list_count_sessions(self, *, limit: int, offset: int) -> list[dict[str, object]]:
        result = await self._session.scalars(
            select(StockCountSessionModel)
            .where(StockCountSessionModel.finished_at.is_not(None))
            .order_by(StockCountSessionModel.finished_at.desc(), StockCountSessionModel.id)
            .limit(limit)
            .offset(offset)
        )
        return [self._count_result(count) for count in result]

    async def get_closed_count(
        self, session_id: UUID, *, actor_id: UUID
    ) -> dict[str, object] | None:
        count = await self._session.scalar(
            select(StockCountSessionModel).where(
                StockCountSessionModel.id == session_id,
                StockCountSessionModel.actor_id == actor_id,
                StockCountSessionModel.finished_at.is_not(None),
            )
        )
        return None if count is None else self._count_result(count)

    async def finish_count_session(
        self, session_id: UUID, *, actor_id: UUID, matches: dict[UUID, int]
    ) -> dict[str, object]:
        count = await self._lock_count_session(session_id, actor_id)
        if count.finished_at is not None:
            return self._count_result(count)

        records = await self._session.execute(
            select(StockMovementModel, ProductModel.name)
            .join(ProductModel, ProductModel.id == StockMovementModel.product_id)
            .where(StockMovementModel.count_session_id == session_id)
            .order_by(ProductModel.name, ProductModel.id)
        )
        entries: list[dict[str, object]] = []
        adjusted = set()
        for movement, name in records:
            assert movement.quantity_after is not None
            adjusted.add(movement.product_id)
            entries.append({
                "product_name": name,
                "before": movement.quantity_after - movement.quantity_delta,
                "counted": movement.quantity_after,
                "movement_id": str(movement.id),
                "reason": movement.reason,
            })

        remaining = matches.keys() - adjusted
        if remaining:
            products = await self._session.scalars(
                select(ProductModel)
                .where(ProductModel.id.in_(remaining))
                .order_by(ProductModel.id)
                .with_for_update()
            )
            current = {product.id: product for product in products}
            if current.keys() != remaining:
                raise StaleStockQuantityError("Un producto ya no está disponible.")
            for product in current.values():
                if product.stock_qty != matches[product.id]:
                    raise StaleStockQuantityError(f"El stock cambió para {product.name}.")
                entries.append({
                    "product_name": product.name,
                    "before": product.stock_qty,
                    "counted": product.stock_qty,
                    "movement_id": None,
                    "reason": None,
                })
        if not entries:
            raise InvalidCatalogValueError("El conteo no tiene resultados para guardar.")

        count.actor_name = await self._session.scalar(
            select(UserModel.display_name).where(UserModel.id == actor_id)
        )
        count.finished_at = await self._session.scalar(select(func.clock_timestamp()))
        count.entries = entries
        await self._session.flush()
        return self._count_result(count)

    async def set_stock(
        self,
        product_id: UUID,
        *,
        quantity: int,
        actor_id: UUID,
        reason: str | None = None,
        minimum_stock: int | None = None,
        expected_quantity: int | None = None,
        count_session_id: UUID | None = None,
    ) -> Product:
        count = (
            await self._lock_count_session(count_session_id, actor_id)
            if count_session_id is not None else None
        )
        statement = select(ProductModel).where(ProductModel.id == product_id).with_for_update()
        model = (await self._session.scalars(statement)).one_or_none()
        if model is None:
            raise ProductNotFoundError
        if count is not None:
            existing = await self._session.scalar(
                select(StockMovementModel).where(
                    StockMovementModel.count_session_id == count.id,
                    StockMovementModel.product_id == product_id,
                )
            )
            if existing is not None and existing.quantity_after == quantity:
                return self._product(model)
            if existing is not None or count.finished_at is not None:
                raise StaleStockQuantityError("El producto o el conteo ya fue confirmado.")
        if expected_quantity is not None and model.stock_qty != expected_quantity:
            raise StaleStockQuantityError(
                "El stock cambió. Actualiza las existencias y vuelve a ajustar"
            )
        if minimum_stock is not None:
            model.minimum_stock = minimum_stock
        delta = quantity - model.stock_qty
        if delta:
            model.stock_qty = quantity
            self._session.add(
                StockMovementModel(
                    product_id=product_id,
                    kind="MANUAL",
                    reason=reason,
                    quantity_delta=delta,
                    quantity_after=quantity,
                    count_session_id=count_session_id,
                    order_item_id=None,
                    actor_user_id=actor_id,
                )
            )
        await self._session.flush()
        return self._product(model)

    async def set_availability(self, product_id: UUID, *, is_available: bool) -> Product:
        model = await self._session.get(ProductModel, product_id)
        if model is None:
            raise ProductNotFoundError
        model.is_available = is_available
        await self._session.flush()
        return self._product(model)
