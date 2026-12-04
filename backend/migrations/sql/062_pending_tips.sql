-- ============================================================================
-- 062_pending_tips.sql
-- Pending tips ("propinas pendientes"). Bar policy pays every tip (card tips
-- too) in cash from the drawer at the close. When the drawer cannot cover
-- them, the unpaid part is a debt to staff, per area, paid first at the next
-- close (or by the owner from outside the drawer).
--
--   cash_sessions   four nullable integer columns, set at the close:
--                   tips_due_cents (that night's tips + pending_in),
--                   tips_paid_cents (what left the drawer as tips),
--                   tips_pending_in_cents (the debt carried in),
--                   tips_pending_after_cents (the debt after the close).
--                   NULL = closed before this feature, or not closed yet.
--   tip_debt_moves  the ledger: one row per change of the debt, split
--                   floor / bar / kitchen, signed (+ owed, - paid);
--                   amount_cents is the sum of the three. Kinds:
--                   OWED_AT_CLOSE, PAID_AT_CLOSE (a close), PAID_BY_OWNER
--                   (owner, money from outside the drawer), PAID_FROM_DRAWER
--                   (owner, cash taken from the open register).
-- On a fresh install init-db runs db.create_all() BEFORE migrations, so the
-- columns and the table may already exist from the model. Everything below
-- is idempotent.
-- Depends on: 061
-- ============================================================================

BEGIN;

DO $$ BEGIN
    IF NOT _applied('061') THEN RAISE EXCEPTION '061 must be applied before 062.'; END IF;
END $$;

ALTER TABLE cash_sessions ADD COLUMN IF NOT EXISTS tips_due_cents           integer;
ALTER TABLE cash_sessions ADD COLUMN IF NOT EXISTS tips_paid_cents          integer;
ALTER TABLE cash_sessions ADD COLUMN IF NOT EXISTS tips_pending_in_cents    integer;
ALTER TABLE cash_sessions ADD COLUMN IF NOT EXISTS tips_pending_after_cents integer;

CREATE TABLE IF NOT EXISTS tip_debt_moves (
    id             varchar(36) PRIMARY KEY,
    kind           varchar(20) NOT NULL,
    session_id     varchar(36) REFERENCES cash_sessions(id),
    floor_cents    integer     NOT NULL,
    bar_cents      integer     NOT NULL,
    kitchen_cents  integer     NOT NULL,
    amount_cents   integer     NOT NULL,
    note           text,
    created_by     varchar(36) NOT NULL REFERENCES users(id),
    authorized_by  varchar(36) REFERENCES users(id),
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- The kind list is replaced every run (drop if present, then add), so a
-- database where an earlier draft of 062 ran with a shorter list gets the
-- full one. Same list as the model (TipDebtMove).
ALTER TABLE tip_debt_moves DROP CONSTRAINT IF EXISTS ck_tip_debt_moves_kind;
ALTER TABLE tip_debt_moves ADD CONSTRAINT ck_tip_debt_moves_kind
    CHECK (kind IN ('OWED_AT_CLOSE','PAID_AT_CLOSE','PAID_BY_OWNER','PAID_FROM_DRAWER'));

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_tip_debt_moves_sum' AND conrelid = 'tip_debt_moves'::regclass) THEN
        ALTER TABLE tip_debt_moves ADD CONSTRAINT ck_tip_debt_moves_sum
            CHECK (amount_cents = floor_cents + bar_cents + kitchen_cents);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS ix_tip_debt_moves_session_id ON tip_debt_moves (session_id);

INSERT INTO schema_migrations (version, name, notes)
VALUES ('062', 'pending_tips', 'Pending tips: four tip columns on cash_sessions, tip_debt_moves ledger.')
ON CONFLICT (version) DO NOTHING;

DO $done$ BEGIN RAISE NOTICE '062_pending_tips: OK'; END $done$;

COMMIT;
