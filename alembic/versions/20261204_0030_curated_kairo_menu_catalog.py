"""Curate real KAIRO menu catalog (dishes & beverages) with verified images and clean stock."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_0030"
down_revision: str | None = "20261204_0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CATEGORIES = [
    ("ca700001-0000-4000-a000-000000000003", "Sopas y Entradas", 1),
    ("ca700001-0000-4000-a000-000000000001", "Arroces y Chaufas", 2),
    ("ca700001-0000-4000-a000-000000000002", "Tallarines y Saltados", 3),
    ("ca700001-0000-4000-a000-000000000004", "Especialidades", 4),
    ("ca700001-0000-4000-a000-000000000005", "Bebidas", 5),
]

# (id, category_id, name, price, stock_qty, min_stock, requires_kitchen, image_url, description)
PRODUCTS = [
    # 1. Sopas y Entradas
    (
        "b0010003-0000-4000-a000-000000000003",
        "ca700001-0000-4000-a000-000000000003",
        "Wantán Frito con Salsa Tamarindo (12 un.)",
        "15.00",
        60,
        10,
        True,
        "https://images.unsplash.com/photo-1496116218417-1a781b1c416c?w=800&auto=format&fit=crop&q=80",
        "Crujientes wantanes rellenos de cerdo sazonado, acompañados de nuestra salsa agridulce de tamarindo.",
    ),
    (
        "b0010003-0000-4000-a000-000000000004",
        "ca700001-0000-4000-a000-000000000003",
        "Siomay al Vapor (6 un.)",
        "17.00",
        45,
        8,
        True,
        "https://images.unsplash.com/photo-1541696432-82c6da8ce7bf?w=800&auto=format&fit=crop&q=80",
        "Bocados tradicionales cantoneses al vapor rellenos de cerdo y langostino con salsa de sillao y ajonjolí.",
    ),
    (
        "b0010003-0000-4000-a000-000000000001",
        "ca700001-0000-4000-a000-000000000003",
        "Sopa Wantán Especial",
        "20.00",
        40,
        8,
        True,
        "https://images.unsplash.com/photo-1547592166-23ac45744acd?w=800&auto=format&fit=crop&q=80",
        "Caldo concentrado al kión con wantanes rellenos, pollo, chancho asado, col china y huevos de codorniz.",
    ),
    (
        "b0010003-0000-4000-a000-000000000002",
        "ca700001-0000-4000-a000-000000000003",
        "Sopa Fuchifú",
        "18.00",
        35,
        8,
        True,
        "https://images.unsplash.com/photo-1582878826629-29b7ad1cdc43?w=800&auto=format&fit=crop&q=80",
        "Sopa ligera y reconfortante de pollo picado, clara de huevo batida, verduras orientales y aceite de ajonjolí.",
    ),
    # 2. Arroces y Chaufas
    (
        "b0010001-0000-4000-a000-000000000002",
        "ca700001-0000-4000-a000-000000000001",
        "Arroz Chaufa de Pollo",
        "19.00",
        60,
        10,
        True,
        "https://images.unsplash.com/photo-1603133872878-684f208fb84b?w=800&auto=format&fit=crop&q=80",
        "Clásico arroz salteado al wok a fuego alto con trozos de pollo, tortilla de huevo, sillao y cebolla china.",
    ),
    (
        "b0010001-0000-4000-a000-000000000003",
        "ca700001-0000-4000-a000-000000000001",
        "Arroz Chaufa de Carne",
        "22.00",
        50,
        10,
        True,
        "https://images.unsplash.com/photo-1543339308-43e59d6b73a6?w=800&auto=format&fit=crop&q=80",
        "Arroz chaufa ahumado al wok con lomo de res macerado en salsa de ostión, huevo y cebolla china.",
    ),
    (
        "b0010001-0000-4000-a000-000000000005",
        "ca700001-0000-4000-a000-000000000001",
        "Arroz Chaufa de Chancho Asado",
        "22.00",
        45,
        10,
        True,
        "https://images.unsplash.com/photo-1569058242253-92a9c755a0ec?w=800&auto=format&fit=crop&q=80",
        "Arroz al wok con láminas de chancho asado estilo char siu, tortilla dorada y toque de aceite de sésamo.",
    ),
    (
        "b0010001-0000-4000-a000-000000000001",
        "ca700001-0000-4000-a000-000000000001",
        "Arroz Chaufa Especial KAIRO",
        "26.00",
        50,
        10,
        True,
        "https://images.unsplash.com/photo-1512058564366-18510be2db19?w=800&auto=format&fit=crop&q=80",
        "Nuestra versión insignia con pollo, chancho asado, langostinos salteados, tortilla de huevo y aroma wok hei.",
    ),
    (
        "b0010001-0000-4000-a000-000000000004",
        "ca700001-0000-4000-a000-000000000001",
        "Aeropuerto Especial",
        "26.00",
        45,
        10,
        True,
        "https://images.unsplash.com/photo-1552611052-33e04de081de?w=800&auto=format&fit=crop&q=80",
        "Fusión contundente de arroz chaufa y fideo tallarín salteados al wok con pollo, chancho, frejolito chino y huevo.",
    ),
    # 3. Tallarines y Saltados
    (
        "b0010002-0000-4000-a000-000000000001",
        "ca700001-0000-4000-a000-000000000002",
        "Tallarín Saltado de Pollo",
        "21.00",
        50,
        10,
        True,
        "https://images.unsplash.com/photo-1585032226651-759b368d7246?w=800&auto=format&fit=crop&q=80",
        "Fideos chinos salteados al wok con pollo jugoso, jolantao, col china, pimiento rojo y salsa de ostión.",
    ),
    (
        "b0010002-0000-4000-a000-000000000002",
        "ca700001-0000-4000-a000-000000000002",
        "Tallarín Saltado de Carne",
        "24.00",
        45,
        10,
        True,
        "https://images.unsplash.com/photo-1617093727343-374698b1b08d?w=800&auto=format&fit=crop&q=80",
        "Tallarines al wok con láminas de res tierna, brócoli, pimiento, cebolla china y reducción oriental.",
    ),
    (
        "b0010002-0000-4000-a000-000000000004",
        "ca700001-0000-4000-a000-000000000002",
        "Tallarín Sam Si",
        "26.00",
        40,
        8,
        True,
        "https://images.unsplash.com/photo-1534422298391-e4f8c172dddb?w=800&auto=format&fit=crop&q=80",
        "Tres sabores en armonía: pollo, chancho asado y langostinos sobre tallarines frescos con verduras crujientes.",
    ),
    (
        "b0010002-0000-4000-a000-000000000003",
        "ca700001-0000-4000-a000-000000000002",
        "Tallarín Taypa Especial",
        "28.00",
        40,
        8,
        True,
        "https://images.unsplash.com/photo-1569718212165-3a8278d5f624?w=800&auto=format&fit=crop&q=80",
        "Plato generoso con pollo, res, chancho asado, langostinos, huevos de codorniz y vegetales orientales al wok.",
    ),
    # 4. Especialidades
    (
        "b0010004-0000-4000-a000-000000000001",
        "ca700001-0000-4000-a000-000000000004",
        "Pollo Chi Jau Kay",
        "25.00",
        45,
        8,
        True,
        "https://images.unsplash.com/photo-1525755662778-989d0524087e?w=800&auto=format&fit=crop&q=80",
        "Pollo crocante enrollado bañado en nuestra salsa salada de mensí, kión y aceite de ajonjolí. Incluye arroz.",
    ),
    (
        "b0010004-0000-4000-a000-000000000002",
        "ca700001-0000-4000-a000-000000000004",
        "Pollo Ti Pa Kay",
        "25.00",
        45,
        8,
        True,
        "https://images.unsplash.com/photo-1562967914-608f82629710?w=800&auto=format&fit=crop&q=80",
        "Pollo arrebozado dorado al punto perfecto, servido con salsa agridulce de tamarindo, piña y pimiento.",
    ),
    (
        "b0010004-0000-4000-a000-000000000003",
        "ca700001-0000-4000-a000-000000000004",
        "Kam Lu Wantán",
        "29.00",
        40,
        8,
        True,
        "https://images.unsplash.com/photo-1540420773420-3366772f4999?w=800&auto=format&fit=crop&q=80",
        "Salteado agridulce de pollo, chancho asado, langostinos, piña, durazno y wantanes crocantes recién fritos.",
    ),
    (
        "b0010004-0000-4000-a000-000000000004",
        "ca700001-0000-4000-a000-000000000004",
        "Chancho con Piña al Wok",
        "26.00",
        40,
        8,
        True,
        "https://images.unsplash.com/photo-1544025162-d76694265947?w=800&auto=format&fit=crop&q=80",
        "Trozos de cerdo crujiente glaseados en salsa agridulce artesanal con piña caramelizada y pimientos.",
    ),
    # 5. Bebidas
    (
        "b0010005-0000-4000-a000-000000000001",
        "ca700001-0000-4000-a000-000000000005",
        "Chicha Morada Clásica (1L)",
        "12.00",
        80,
        15,
        False,
        "https://images.unsplash.com/photo-1556881286-fc6915169721?w=800&auto=format&fit=crop&q=80",
        "Jarra de 1 litro de chicha morada natural preparada con maíz morado, piña, canela, clavo y limón fresco.",
    ),
    (
        "b0010005-0000-4000-a000-000000000005",
        "ca700001-0000-4000-a000-000000000005",
        "Limonada de Hierba Luisa (1L)",
        "12.00",
        70,
        15,
        False,
        "https://images.unsplash.com/photo-1513558161293-cdaf765ed2fd?w=800&auto=format&fit=crop&q=80",
        "Refrescante jarra de limonada recién exprimida infusionada con hojas frescas de hierba luisa.",
    ),
    (
        "b0010005-0000-4000-a000-000000000002",
        "ca700001-0000-4000-a000-000000000005",
        "Inca Kola 500ml",
        "5.50",
        100,
        20,
        False,
        "https://images.unsplash.com/photo-1596343540266-130b3dbb1158?w=800&auto=format&fit=crop&q=80",
        "Gaseosa Inca Kola personal 500 ml bien helada, el acompañante clásico del chifa peruano.",
    ),
    (
        "b0010005-0000-4000-a000-000000000003",
        "ca700001-0000-4000-a000-000000000005",
        "Coca-Cola 500ml",
        "5.50",
        100,
        20,
        False,
        "https://images.unsplash.com/photo-1554866585-cd94860890b7?w=800&auto=format&fit=crop&q=80",
        "Gaseosa Coca-Cola sabor original 500 ml servida bien fría.",
    ),
    (
        "b0010005-0000-4000-a000-000000000006",
        "ca700001-0000-4000-a000-000000000005",
        "Agua Mineral San Luis 625ml",
        "4.50",
        90,
        15,
        False,
        "https://images.unsplash.com/photo-1523362628745-0c100150b504?w=800&auto=format&fit=crop&q=80",
        "Agua mineral sin gas 625 ml helada o sin helar.",
    ),
    (
        "b0010005-0000-4000-a000-000000000004",
        "ca700001-0000-4000-a000-000000000005",
        "Té Jazmín Caliente",
        "6.00",
        80,
        15,
        False,
        "https://images.unsplash.com/photo-1576092768241-dec231879fc3?w=800&auto=format&fit=crop&q=80",
        "Infusión aromática tradicional de hojas de té verde con flores de jazmín.",
    ),
]


def upgrade() -> None:
    conn = op.get_bind()

    # 1. Upsert the 5 curated categories with clean sort_order
    for cat_id, name, sort_order in CATEGORIES:
        conn.execute(
            sa.text(
                """
                INSERT INTO public.categories (id, name, is_active, sort_order)
                VALUES (:id, :name, TRUE, :sort_order)
                ON CONFLICT (id) DO UPDATE
                SET name = EXCLUDED.name,
                    is_active = TRUE,
                    sort_order = EXCLUDED.sort_order
                """
            ),
            {"id": cat_id, "name": name, "sort_order": sort_order},
        )

    curated_ids = [p[0] for p in PRODUCTS]

    # 2. Delete unreferenced old/test products outside curated catalog
    conn.execute(
        sa.text(
            """
            DELETE FROM public.products p
            WHERE p.id::text <> ALL(:curated_ids)
              AND NOT EXISTS (
                SELECT 1 FROM public.order_items oi WHERE oi.product_id = p.id
              )
              AND NOT EXISTS (
                SELECT 1 FROM public.stock_movements sm WHERE sm.product_id = p.id
              )
            """
        ),
        {"curated_ids": curated_ids},
    )

    # 3. Deactivate any remaining legacy products that have historical orders
    conn.execute(
        sa.text(
            """
            UPDATE public.products
            SET is_available = FALSE, stock_qty = 0
            WHERE id::text <> ALL(:curated_ids)
            """
        ),
        {"curated_ids": curated_ids},
    )

    # 4. Upsert all 23 curated real KAIRO dishes & drinks with verified HTTP 200 images
    for (
        prod_id,
        category_id,
        name,
        price,
        stock_qty,
        minimum_stock,
        requires_kitchen,
        image_url,
        description,
    ) in PRODUCTS:
        conn.execute(
            sa.text(
                """
                INSERT INTO public.products (
                    id, category_id, name, price, minimum_stock, stock_qty,
                    requires_kitchen, is_available, image_url, description
                )
                VALUES (
                    :id, :category_id, :name, :price, :minimum_stock, :stock_qty,
                    :requires_kitchen, TRUE, :image_url, :description
                )
                ON CONFLICT (id) DO UPDATE
                SET category_id = EXCLUDED.category_id,
                    name = EXCLUDED.name,
                    price = EXCLUDED.price,
                    minimum_stock = EXCLUDED.minimum_stock,
                    stock_qty = EXCLUDED.stock_qty,
                    requires_kitchen = EXCLUDED.requires_kitchen,
                    is_available = TRUE,
                    image_url = EXCLUDED.image_url,
                    description = EXCLUDED.description
                """
            ),
            {
                "id": prod_id,
                "category_id": category_id,
                "name": name,
                "price": price,
                "minimum_stock": minimum_stock,
                "stock_qty": stock_qty,
                "requires_kitchen": requires_kitchen,
                "image_url": image_url,
                "description": description,
            },
        )


def downgrade() -> None:
    # Data curation migration; keep catalog intact on downgrade.
    pass
