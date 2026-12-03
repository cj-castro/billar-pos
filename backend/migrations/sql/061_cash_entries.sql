-- ============================================================================
-- 061_cash_entries.sql
-- Cash put INTO the open drawer (refilling the fund, covering tips), recorded
-- by a manager (with a manager PIN) or the owner. It counts in the expected
-- cash of the session.
--
--   cash_entries   one row per entry: amount in integer cents, where it came
--                  from (SAFE, OWNER, OTHER), a note, who typed it and who
--                  authorized it.
-- On a fresh install init-db runs db.create_all() BEFORE migrations, so the
-- table may already exist from the model. Everything below is idempotent.
-- Depends on: 060
-- ============================================================================

BEGIN;

DO $$ BEGIN
    IF NOT _applied('060') THEN RAISE EXCEPTION '060 must be applied before 061.'; END IF;
END $$;

CREATE TABLE IF NOT EXISTS cash_entries (
    id            varchar(36) PRIMARY KEY,
    session_id    varchar(36) NOT NULL REFERENCES cash_sessions(id),
    amount_cents  integer     NOT NULL,
    source        varchar(10) NOT NULL,
    note          text        NOT NULL,
    created_by    varchar(36) NOT NULL REFERENCES users(id),
    authorized_by varchar(36) NOT NULL REFERENCES users(id),
    created_at    timestamptz NOT NULL DEFAULT now()
);

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_cash_entries_amount_positive' AND conrelid = 'cash_entries'::regclass) THEN
        ALTER TABLE cash_entries ADD CONSTRAINT ck_cash_entries_amount_positive CHECK (amount_cents > 0);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_cash_entries_source' AND conrelid = 'cash_entries'::regclass) THEN
        ALTER TABLE cash_entries ADD CONSTRAINT ck_cash_entries_source CHECK (source IN ('SAFE','OWNER','OTHER'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_cash_entries_note_not_blank' AND conrelid = 'cash_entries'::regclass) THEN
        ALTER TABLE cash_entries ADD CONSTRAINT ck_cash_entries_note_not_blank CHECK (length(btrim(note)) > 0);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS ix_cash_entries_session_id ON cash_entries (session_id);

INSERT INTO schema_migrations (version, name, notes)
VALUES ('061', 'cash_entries', 'Cash put into the open drawer: cash_entries.')
ON CONFLICT (version) DO NOTHING;

DO $done$ BEGIN RAISE NOTICE '061_cash_entries: OK'; END $done$;

COMMIT;
