-- ============================================================================
-- 059_delivery_apps.sql
-- Delivery orders from more than one app (Rappi and Uber Eats), and the total
-- printed on the app's own ticket.
--
--   tickets.delivery_app     which app the order came from: RAPPI or UBER_EATS.
--                            Only DELIVERY tickets use it; other tickets keep NULL.
--   tickets.app_total_cents  the total printed on the app's ticket, in integer
--                            cents. The POS total is compared against it later.
-- Every DELIVERY ticket that exists today was a Rappi order, so they are
-- backfilled to RAPPI.
-- On a fresh install init-db runs db.create_all() BEFORE migrations, so the
-- columns may already exist from the model. Everything below is idempotent.
-- Depends on: 058
-- ============================================================================

BEGIN;

DO $$ BEGIN
    IF NOT _applied('058') THEN RAISE EXCEPTION '058 must be applied before 059.'; END IF;
END $$;

ALTER TABLE tickets ADD COLUMN IF NOT EXISTS delivery_app    varchar(20);
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS app_total_cents integer;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tickets_delivery_app_check' AND conrelid = 'tickets'::regclass) THEN
        ALTER TABLE tickets ADD CONSTRAINT tickets_delivery_app_check
            CHECK (delivery_app IN ('RAPPI','UBER_EATS'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tickets_app_total_cents_check' AND conrelid = 'tickets'::regclass) THEN
        ALTER TABLE tickets ADD CONSTRAINT tickets_app_total_cents_check
            CHECK (app_total_cents >= 0);
    END IF;
END $$;

UPDATE tickets SET delivery_app = 'RAPPI' WHERE ticket_type = 'DELIVERY' AND delivery_app IS NULL;

INSERT INTO schema_migrations (version, name, notes)
VALUES ('059', 'delivery_apps', 'tickets.delivery_app (RAPPI/UBER_EATS, backfilled RAPPI for DELIVERY) and tickets.app_total_cents.')
ON CONFLICT (version) DO NOTHING;

DO $done$ BEGIN RAISE NOTICE '059_delivery_apps: OK'; END $done$;

COMMIT;
