-- ============================================================================
-- 065_open_ticket_rule_ignores_requested_bill.sql
-- "One OPEN ticket per table" no longer counts a ticket whose bill was
-- requested ("cuenta solicitada").
--
-- Why: requesting the bill on a pool table stops the timer and marks the table
-- AVAILABLE for the next group, but the unpaid ticket stays on that table
-- until it is paid. The old rule still counted it, so the floor showed the
-- table Disponible while opening a ticket there, or moving one there, crashed
-- with uq_tickets_open_per_resource ("Transfer failed"; Bola 8, 6 Dec 2026,
-- six failed opens and one failed move in three minutes).
-- The application side (table_svc) keeps a later payment / move of the old
-- ticket from freeing the table under the new group.
--
-- Same index name, and app/__init__.py (init-db, every start) creates the same
-- definition, so a restart never brings back the stricter rule.
-- Less strict than before: existing data always satisfies it.
-- Depends on: 064
-- ============================================================================

BEGIN;

DO $$ BEGIN
    IF NOT _applied('064') THEN RAISE EXCEPTION '064 must be applied before 065.'; END IF;
END $$;

DROP INDEX IF EXISTS uq_tickets_open_per_resource;
CREATE UNIQUE INDEX uq_tickets_open_per_resource
    ON tickets (resource_id)
    WHERE status = 'OPEN' AND payment_requested IS NOT TRUE;

INSERT INTO schema_migrations (version, name, notes)
VALUES ('065', 'open_ticket_rule_ignores_requested_bill',
        'uq_tickets_open_per_resource ignores tickets with the bill requested (pool table re-used).')
ON CONFLICT (version) DO NOTHING;

DO $done$ BEGIN RAISE NOTICE '065_open_ticket_rule_ignores_requested_bill: OK'; END $done$;

COMMIT;
