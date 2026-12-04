"""Allow one-time cash_shift_id and method_code settlement on deferred ADVANCE payments."""

from collections.abc import Sequence

from alembic import op

revision: str = "20261204_0023"
down_revision: str | Sequence[str] | None = "20261204_0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.protect_payment_history()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'No se permite eliminar un pago registrado' USING ERRCODE = '23514';
            END IF;

            IF (NEW.id, NEW.order_id, NEW.table_account_id, NEW.kind, NEW.amount,
                NEW.reference_code, NEW.recorded_by_user_id,
                NEW.recorded_at, NEW.operation_request_id, NEW.allocation_request_id)
               IS DISTINCT FROM
               (OLD.id, OLD.order_id, OLD.table_account_id, OLD.kind, OLD.amount,
                OLD.reference_code, OLD.recorded_by_user_id,
                OLD.recorded_at, OLD.operation_request_id, OLD.allocation_request_id) THEN
                RAISE EXCEPTION 'Los datos financieros del pago son inmutables' USING ERRCODE = '23514';
            END IF;

            IF (NEW.cash_shift_id, NEW.method_code)
               IS DISTINCT FROM
               (OLD.cash_shift_id, OLD.method_code) THEN
                IF OLD.kind <> 'ADVANCE'
                   OR OLD.cash_shift_id IS NOT NULL
                   OR NEW.cash_shift_id IS NULL THEN
                    RAISE EXCEPTION 'Los datos financieros del pago son inmutables'
                        USING ERRCODE = '23514';
                END IF;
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
        """
    )


def downgrade() -> None:
    op.execute(
        """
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
        """
    )
