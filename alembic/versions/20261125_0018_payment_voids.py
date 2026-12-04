"""Preserve supervised payment reversals and report net collections."""

import sqlalchemy as sa
from alembic import op

revision = "20261125_0018"
down_revision = "20261125_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "payment_voids",
        sa.Column(
            "payment_id",
            sa.Uuid(),
            sa.ForeignKey("public.payments.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column(
            "actor_id",
            sa.Uuid(),
            sa.ForeignKey("public.users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.Column("reason", sa.String(300), nullable=False),
        schema="public",
    )
    op.execute("""
        CREATE TRIGGER kairo_audit_change AFTER INSERT ON public.payment_voids
        FOR EACH ROW EXECUTE FUNCTION public.kairo_audit_track('payment_id', 'reason')
    """)
    op.execute("""
        CREATE TRIGGER kairo_void_immutable BEFORE UPDATE OR DELETE ON public.payment_voids
        FOR EACH STATEMENT EXECUTE FUNCTION public.kairo_audit_immutable()
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.validate_payment_insert()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        DECLARE
            v_total NUMERIC(12,2);
            v_paid NUMERIC(12,2);
            v_modality VARCHAR(12);
            v_required NUMERIC(12,2);
            v_account_status VARCHAR(12);
        BEGIN
            IF NEW.order_id IS NOT NULL THEN
                SELECT o.total_amount, o.modality INTO v_total, v_modality
                  FROM public.orders AS o
                 WHERE o.id = NEW.order_id FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Pedido % inexistente', NEW.order_id USING ERRCODE = '23503';
                END IF;
                IF NEW.kind = 'ADVANCE' THEN
                    IF v_modality NOT IN ('PICKUP', 'DELIVERY') THEN
                        RAISE EXCEPTION 'La modalidad LOCAL no admite anticipo' USING ERRCODE = '23514';
                    END IF;
                    v_required := CEIL(v_total * 50) / 100;
                    IF NEW.amount <> v_required THEN
                        RAISE EXCEPTION 'El anticipo debe ser % y se recibió %', v_required, NEW.amount
                            USING ERRCODE = '23514';
                    END IF;
                END IF;
                SELECT COALESCE(SUM(p.amount), 0) INTO v_paid
                  FROM public.payments AS p WHERE p.order_id = NEW.order_id
                   AND NOT EXISTS (SELECT 1 FROM public.payment_voids v WHERE v.payment_id = p.id);
            ELSE
                SELECT a.status INTO v_account_status
                  FROM public.table_accounts AS a
                 WHERE a.id = NEW.table_account_id
                 FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Cuenta de mesa % inexistente', NEW.table_account_id
                        USING ERRCODE = '23503';
                END IF;
                IF v_account_status <> 'OPEN' OR NEW.kind <> 'COLLECTION' THEN
                    RAISE EXCEPTION 'La cuenta no admite el pago solicitado' USING ERRCODE = '23514';
                END IF;
                SELECT COALESCE(SUM(o.total_amount), 0) INTO v_total
                  FROM public.orders AS o
                 WHERE o.table_account_id = NEW.table_account_id AND o.status NOT IN ('REJECTED', 'CANCELLED');
                SELECT COALESCE(SUM(p.amount), 0) INTO v_paid
                  FROM public.payments AS p
                 WHERE p.table_account_id = NEW.table_account_id
                   AND NOT EXISTS (SELECT 1 FROM public.payment_voids v WHERE v.payment_id = p.id);
                SELECT v_paid + COALESCE(SUM(p.amount), 0) INTO v_paid
                  FROM public.payments AS p
                  JOIN public.orders AS o ON o.id = p.order_id
                 WHERE o.table_account_id = NEW.table_account_id
                   AND NOT EXISTS (SELECT 1 FROM public.payment_voids v WHERE v.payment_id = p.id);
            END IF;
            IF v_paid + NEW.amount > v_total THEN
                RAISE EXCEPTION 'El pago supera el saldo pendiente' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.protect_payment_history()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'No se permite eliminar un pago registrado' USING ERRCODE = '23514';
            END IF;
            IF (NEW.id, NEW.order_id, NEW.table_account_id, NEW.kind, NEW.amount,
                NEW.method_code, NEW.reference_code, NEW.recorded_by_user_id,
                NEW.recorded_at, NEW.operation_request_id, NEW.cash_shift_id, NEW.allocation_request_id)
               IS DISTINCT FROM
               (OLD.id, OLD.order_id, OLD.table_account_id, OLD.kind, OLD.amount,
                OLD.method_code, OLD.reference_code, OLD.recorded_by_user_id,
                OLD.recorded_at, OLD.operation_request_id, OLD.cash_shift_id, OLD.allocation_request_id) THEN
                RAISE EXCEPTION 'Los datos financieros del pago son inmutables' USING ERRCODE = '23514';
            END IF;
            IF (NEW.refund_decision, NEW.refund_decided_by_user_id, NEW.refund_decided_at)
               IS NOT DISTINCT FROM
               (OLD.refund_decision, OLD.refund_decided_by_user_id, OLD.refund_decided_at) THEN
                RETURN NEW;
            END IF;
            IF OLD.kind <> 'ADVANCE' OR OLD.refund_decision IS NOT NULL
               OR NEW.refund_decision IS NULL OR NEW.refund_decided_by_user_id IS NULL
               OR NEW.refund_decided_at IS NULL THEN
                RAISE EXCEPTION 'La decisión del anticipo solo se registra una vez'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE OR REPLACE VIEW public.order_payment_summary AS
        SELECT
            o.id AS order_id,
            o.modality,
            o.total_amount,
            CASE WHEN o.modality IN ('PICKUP','DELIVERY')
                THEN (CEIL(o.total_amount * 50) / 100)::NUMERIC(12,2)
                ELSE 0::NUMERIC(12,2)
            END AS required_advance,
            CASE WHEN o.modality IN ('PICKUP','DELIVERY')
                THEN (o.total_amount - CEIL(o.total_amount * 50) / 100)::NUMERIC(12,2)
                ELSE o.total_amount
            END AS remaining_after_required_advance,
            COALESCE(SUM(p.amount) FILTER (WHERE p.kind = 'ADVANCE'), 0)::NUMERIC(12,2)
                AS recorded_advance,
            COALESCE(SUM(p.amount), 0)::NUMERIC(12,2) AS paid_total,
            (o.total_amount - COALESCE(SUM(p.amount), 0))::NUMERIC(12,2)
                AS balance_due
        FROM public.orders o
        LEFT JOIN public.payments p ON p.order_id = o.id
            AND NOT EXISTS (SELECT 1 FROM public.payment_voids v WHERE v.payment_id = p.id)
        GROUP BY o.id, o.modality, o.total_amount
    """)


def downgrade() -> None:
    raise RuntimeError("Downgrading supervised reversals would discard financial history")
