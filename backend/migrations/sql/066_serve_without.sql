-- ============================================================================
-- 066_serve_without.sql
-- "Servir sin": a dish whose only short ingredients are marked "se puede
-- omitir" can be sold without them, after staff ask the customer.
--
--   insumos_base.can_omit            recipe line may be left out (default false,
--                                    so every existing recipe behaves as before)
--   ticket_line_items.omitted_items  JSON list of {inventory_item_id, name} that
--                                    were left out of this order line (NULL = none)
-- Depends on: 065
-- ============================================================================

BEGIN;

DO $$ BEGIN
    IF NOT _applied('065') THEN RAISE EXCEPTION '065 must be applied before 066.'; END IF;
END $$;

ALTER TABLE insumos_base
    ADD COLUMN IF NOT EXISTS can_omit BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE ticket_line_items
    ADD COLUMN IF NOT EXISTS omitted_items JSONB;

INSERT INTO schema_migrations (version, name, notes)
VALUES ('066', 'serve_without',
        'insumos_base.can_omit and ticket_line_items.omitted_items (Servir sin).')
ON CONFLICT (version) DO NOTHING;

DO $done$ BEGIN RAISE NOTICE '066_serve_without: OK'; END $done$;

COMMIT;
