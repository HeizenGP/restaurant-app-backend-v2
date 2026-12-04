"""REST endpoints for approved M02 RF-M02-01..04 only."""

import base64
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import requests
from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import text

from restaurant_app.core.dependencies import DatabaseSession
from restaurant_app.modules.m01_access.adapters.inbound.http.dependencies import CurrentPrincipal
from restaurant_app.modules.m01_access.domain.entities import SessionKind
from restaurant_app.modules.m02_catalog_stock.adapters.inbound.http.dependencies import CatalogAdmin
from restaurant_app.modules.m02_catalog_stock.adapters.inbound.http.schemas import (
    AvailabilityRequest,
    CatalogProductResponse,
    CategoryRequest,
    CategoryResponse,
    CategorySettingsRequest,
    FinishStockCountRequest,
    ImageUploadRequest,
    ImageUploadResponse,
    ProductCreateRequest,
    ProductPatchRequest,
    ProductResponse,
    StockSetRequest,
)
from restaurant_app.modules.m02_catalog_stock.adapters.outbound import (
    SqlAlchemyCatalogRepository,
)
from restaurant_app.modules.m02_catalog_stock.application.use_cases.adjust_stock import AdjustStock
from restaurant_app.modules.m02_catalog_stock.application.use_cases.list_catalog import (
    ListCategories,
    ListProducts,
)
from restaurant_app.modules.m02_catalog_stock.application.use_cases.save_category import (
    SaveCategory,
)
from restaurant_app.modules.m02_catalog_stock.application.use_cases.save_product import SaveProduct
from restaurant_app.modules.m02_catalog_stock.application.use_cases.set_product_availability import (
    SetProductAvailability,
)

router = APIRouter(prefix="/catalog", tags=["M02 catalog"])


@router.get("/categories", response_model=list[CategoryResponse])
async def list_categories(session: DatabaseSession) -> list[CategoryResponse]:
    categories = await ListCategories(SqlAlchemyCatalogRepository(session))()
    return [CategoryResponse.from_domain(category) for category in categories]


@router.get("/categories/{category_id}/products", response_model=list[CatalogProductResponse])
async def list_products(
    category_id: UUID, session: DatabaseSession
) -> list[CatalogProductResponse]:
    products = await ListProducts(SqlAlchemyCatalogRepository(session))(category_id)
    return [CatalogProductResponse.from_domain(product) for product in products]


class ProductReviewRequest(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=320)


@router.get("/products/ratings")
async def list_product_ratings(
    session: DatabaseSession,
) -> dict[str, dict[str, object]]:
    rows = (
        await session.execute(
            text(
                """
                SELECT product_id::text, ROUND(AVG(rating)::numeric, 1), COUNT(*)
                FROM public.product_reviews
                GROUP BY product_id
                """
            )
        )
    ).all()
    return {
        str(row[0]): {"average": float(row[1]), "count": int(row[2])}
        for row in rows
    }


@router.get("/products/{product_id}/reviews")
async def list_product_reviews(
    product_id: UUID,
    session: DatabaseSession,
) -> dict[str, object]:
    summary = (
        await session.execute(
            text(
                """
                SELECT COALESCE(ROUND(AVG(rating)::numeric, 1), 0), COUNT(*)
                FROM public.product_reviews
                WHERE product_id = :product_id
                """
            ),
            {"product_id": product_id},
        )
    ).one()
    rows = (
        await session.execute(
            text(
                """
                SELECT r.id::text, u.display_name, r.rating, r.comment, r.updated_at
                FROM public.product_reviews r
                JOIN public.users u ON u.id = r.user_id
                WHERE r.product_id = :product_id
                ORDER BY r.updated_at DESC
                LIMIT 30
                """
            ),
            {"product_id": product_id},
        )
    ).all()
    return {
        "average": float(summary[0] or 0),
        "count": int(summary[1] or 0),
        "reviews": [
            {
                "id": row[0],
                "user_name": row[1],
                "rating": int(row[2]),
                "comment": row[3],
                "updated_at": row[4].isoformat() if row[4] else None,
            }
            for row in rows
        ],
    }


@router.put("/products/{product_id}/reviews")
async def upsert_product_review(
    product_id: UUID,
    payload: ProductReviewRequest,
    principal: CurrentPrincipal,
    session: DatabaseSession,
) -> dict[str, object]:
    if principal.kind is not SessionKind.USER or principal.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inicia sesión con tu cuenta para valorar este plato.",
        )
    comment = payload.comment.strip() if payload.comment else None
    if comment == "":
        comment = None
    now = datetime.now(UTC)
    await session.execute(
        text(
            """
            INSERT INTO public.product_reviews (product_id, user_id, rating, comment, created_at, updated_at)
            VALUES (:product_id, :user_id, :rating, :comment, :now, :now)
            ON CONFLICT (product_id, user_id) DO UPDATE
            SET rating = EXCLUDED.rating,
                comment = EXCLUDED.comment,
                updated_at = EXCLUDED.updated_at
            """
        ),
        {
            "product_id": product_id,
            "user_id": principal.user_id,
            "rating": payload.rating,
            "comment": comment,
            "now": now,
        },
    )
    await session.flush()
    return await list_product_reviews(product_id, session)


@router.get("/products", response_model=list[CatalogProductResponse])
async def list_all_products(
    session: DatabaseSession, category_id: UUID | None = None
) -> list[CatalogProductResponse]:
    repo = SqlAlchemyCatalogRepository(session)
    if category_id is not None:
        products = await repo.list_products(category_id)
    else:
        products = await repo.list_all_products()
    return [CatalogProductResponse.from_domain(product) for product in products]


@router.get("/admin/categories", response_model=list[CategoryResponse])
async def list_staff_categories(actor: CatalogAdmin, session: DatabaseSession) -> list[CategoryResponse]:
    categories = await SqlAlchemyCatalogRepository(session).list_categories(active_only=False)
    return [CategoryResponse.from_domain(category) for category in categories]


@router.get("/admin/products", response_model=list[CatalogProductResponse])
async def list_staff_products(actor: CatalogAdmin, session: DatabaseSession) -> list[CatalogProductResponse]:
    products = await SqlAlchemyCatalogRepository(session).list_all_products(active_only=False)
    return [CatalogProductResponse.from_domain(product) for product in products]


@router.patch("/categories/{category_id}/settings", response_model=CategoryResponse)
async def update_category_settings(
    category_id: UUID, payload: CategorySettingsRequest, actor: CatalogAdmin, session: DatabaseSession
) -> CategoryResponse:
    category = await SqlAlchemyCatalogRepository(session).update_category_settings(
        category_id, is_active=payload.is_active, sort_order=payload.sort_order,
    )
    return CategoryResponse.from_domain(category)


@router.get("/stock/movements")
async def list_stock_movements(
    actor: CatalogAdmin, session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    product_id: UUID | None = None,
    kind: str | None = None,
    recorded_from: AwareDatetime | None = None,
    recorded_before: AwareDatetime | None = None,
) -> list[dict[str, object]]:
    if recorded_from is not None and recorded_before is not None and recorded_from >= recorded_before:
        raise HTTPException(status_code=422, detail="El rango de fechas no es válido.")
    return await SqlAlchemyCatalogRepository(session).list_stock_movements(
        limit=limit,
        offset=offset,
        product_id=product_id,
        kind=kind,
        recorded_from=recorded_from,
        recorded_before=recorded_before,
    )


@router.get("/stock/count-sessions")
async def list_stock_count_sessions(
    actor: CatalogAdmin,
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[dict[str, object]]:
    return await SqlAlchemyCatalogRepository(session).list_count_sessions(limit=limit, offset=offset)


@router.get("/stock/count-sessions/{count_id}")
async def get_closed_stock_count_session(
    count_id: UUID, actor: CatalogAdmin, session: DatabaseSession
) -> dict[str, object]:
    assert actor.user_id is not None
    count = await SqlAlchemyCatalogRepository(session).get_closed_count(
        count_id, actor_id=actor.user_id
    )
    if count is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No hay un conteo finalizado con ese código.")
    return count


@router.put("/stock/count-sessions/{count_id}")
async def finish_stock_count_session(
    count_id: UUID, payload: FinishStockCountRequest, actor: CatalogAdmin, session: DatabaseSession
) -> dict[str, object]:
    assert actor.user_id is not None
    return await SqlAlchemyCatalogRepository(session).finish_count_session(
        count_id,
        actor_id=actor.user_id,
        matches={entry.product_id: entry.quantity for entry in payload.matches},
    )


@router.post("/categories", response_model=CategoryResponse, status_code=status.HTTP_201_CREATED)
async def create_category(
    payload: CategoryRequest, actor: CatalogAdmin, session: DatabaseSession
) -> CategoryResponse:
    category = await SaveCategory(SqlAlchemyCatalogRepository(session))(
        actor=actor, name=payload.name
    )
    return CategoryResponse.from_domain(category)


@router.patch("/categories/{category_id}", response_model=CategoryResponse)
async def rename_category(
    category_id: UUID, payload: CategoryRequest, actor: CatalogAdmin, session: DatabaseSession
) -> CategoryResponse:
    category = await SaveCategory(SqlAlchemyCatalogRepository(session))(
        actor=actor, name=payload.name, category_id=category_id
    )
    return CategoryResponse.from_domain(category)


@router.post("/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
async def create_product(
    payload: ProductCreateRequest, actor: CatalogAdmin, session: DatabaseSession
) -> ProductResponse:
    product = await SaveProduct(SqlAlchemyCatalogRepository(session))(
        actor=actor,
        category_id=payload.category_id,
        name=payload.name,
        price=payload.price,
        image_url=payload.image_url,
        description=payload.description,
        requires_kitchen=payload.requires_kitchen,
    )
    return ProductResponse.from_domain(product)


@router.patch("/products/{product_id}", response_model=ProductResponse)
async def update_product(
    product_id: UUID, payload: ProductPatchRequest, actor: CatalogAdmin, session: DatabaseSession
) -> ProductResponse:
    product = await SaveProduct(SqlAlchemyCatalogRepository(session))(
        actor=actor,
        product_id=product_id,
        category_id=payload.category_id,
        name=payload.name,
        price=payload.price,
        image_url=payload.image_url,
        description=payload.description,
        requires_kitchen=payload.requires_kitchen,
    )
    return ProductResponse.from_domain(product)


@router.put("/products/{product_id}/stock", response_model=ProductResponse)
async def set_stock(
    product_id: UUID, payload: StockSetRequest, actor: CatalogAdmin, session: DatabaseSession
) -> ProductResponse:
    product = await AdjustStock(SqlAlchemyCatalogRepository(session))(
        actor=actor, product_id=product_id, quantity=payload.quantity, reason=payload.reason, minimum_stock=payload.minimum_stock, expected_quantity=payload.expected_quantity, count_session_id=payload.count_session_id
    )
    return ProductResponse.from_domain(product)


@router.patch("/products/{product_id}/availability", response_model=ProductResponse)
async def set_availability(
    product_id: UUID, payload: AvailabilityRequest, actor: CatalogAdmin, session: DatabaseSession
) -> ProductResponse:
    product = await SetProductAvailability(SqlAlchemyCatalogRepository(session))(
        actor=actor, product_id=product_id, is_available=payload.is_available
    )
    return ProductResponse.from_domain(product)


@router.post(
    "/upload-image",
    response_model=ImageUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Subir imagen de producto a almacenamiento del backend",
)
async def upload_catalog_image(
    payload: ImageUploadRequest,
    request: Request,
    actor: CatalogAdmin,
) -> ImageUploadResponse:
    raw_b64 = payload.data_base64
    if "," in raw_b64:
        raw_b64 = raw_b64.split(",", 1)[1]

    try:
        image_bytes = base64.b64decode(raw_b64)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Los datos de imagen en base64 no son válidos.",
        )

    # Límite de tamaño: 10 MB
    max_size = 10 * 1024 * 1024
    if len(image_bytes) > max_size:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"La imagen supera el límite permitido de 10 MB (pesa {len(image_bytes) / (1024 * 1024):.1f} MB).",
        )

    if len(image_bytes) == 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="El archivo de imagen no contiene datos.",
        )

    original_name = Path(payload.filename).name
    ext = Path(original_name).suffix.lower()
    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        ext = ".jpg"

    clean_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", Path(original_name).stem)[:30]
    unique_filename = f"plato_{uuid4().hex[:8]}_{clean_stem}{ext}"

    uploads_dir = Path("uploads/products")
    uploads_dir.mkdir(parents=True, exist_ok=True)
    target_path = uploads_dir / unique_filename
    target_path.write_bytes(image_bytes)

    base_url = str(request.base_url).rstrip("/")
    fallback_url = f"{base_url}/uploads/products/{unique_filename}"
    final_url = fallback_url

    # Respaldo permanente en CDN en la nube (sin problemas de disco efímero en Render)
    try:
        resp = requests.post(
            "https://freeimage.host/api/1/upload",
            data={
                "key": "6d207e02198a847aa98d0a2a901485a5",
                "action": "upload",
            },
            files={"source": (unique_filename, image_bytes)},
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json()
            cloud_url = data.get("image", {}).get("url")
            if cloud_url and cloud_url.startswith("https://"):
                final_url = cloud_url
    except Exception:
        # Si falla el CDN externo, mantiene la URL estática local/servidor
        pass

    return ImageUploadResponse(
        image_url=final_url,
        filename=unique_filename,
        size_bytes=len(image_bytes),
    )

