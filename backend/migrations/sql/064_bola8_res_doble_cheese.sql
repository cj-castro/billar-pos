-- ============================================================================
-- 064_bola8_res_doble_cheese.sql
-- BOLA 8 ONLY: a Hamburguesa Res Doble sale deducts 1 slice of Queso Amarillo,
-- like Hamburguesa Res (confirmed by the owner, 2026-12-04). 063 fixed the
-- burger recipes but Res Doble had no cheese in it.
-- Does nothing on any other pool hall: runs only when settings 'venue.name' is
-- exactly 'Bola 8 Pool Club'. Skipped with a NOTICE if the product or the menu
-- item is not found by exact name. Writes an audit_log row (user = first
-- active ADMIN), like editing the recipe in the menu screen.
-- Depends on: 063
-- ============================================================================

BEGIN;

DO $$ BEGIN
    IF NOT _applied('063') THEN RAISE EXCEPTION '063 must be applied before 064.'; END IF;
END $$;

DO $$
DECLARE
    v_owner varchar; v_menu varchar; v_item varchar; v_row varchar; v_qty numeric;
BEGIN
    IF COALESCE((SELECT value FROM settings WHERE key = 'venue.name'), '') <> 'Bola 8 Pool Club' THEN
        RAISE NOTICE '064: not Bola 8 Pool Club, nothing to do';
        RETURN;
    END IF;
    SELECT id INTO v_owner FROM users WHERE role = 'ADMIN' AND is_active IS TRUE ORDER BY created_at LIMIT 1;
    SELECT id INTO v_menu FROM menu_items WHERE name = 'Hamburguesa Res Doble' AND is_active IS TRUE ORDER BY id LIMIT 1;
    SELECT id INTO v_item FROM inventory_items WHERE name = 'Queso Amarillo' AND is_active IS TRUE ORDER BY created_at LIMIT 1;
    IF v_menu IS NULL OR v_item IS NULL THEN
        RAISE NOTICE '064: skipped, Hamburguesa Res Doble or Queso Amarillo not found';
        RETURN;
    END IF;

    SELECT id, quantity INTO v_row, v_qty FROM insumos_base WHERE menu_item_id = v_menu AND inventory_item_id = v_item;
    IF v_row IS NOT NULL AND v_qty = 1 THEN
        RETURN;
    ELSIF v_row IS NULL THEN
        INSERT INTO insumos_base (id, menu_item_id, inventory_item_id, quantity, deduction_unit_key, notes, created_at)
        VALUES (gen_random_uuid()::text, v_menu, v_item, 1,
                (SELECT base_unit_key FROM inventory_items WHERE id = v_item), '064 queso en Res Doble', now());
    ELSE
        UPDATE insumos_base SET quantity = 1 WHERE id = v_row;
    END IF;
    INSERT INTO audit_log (user_id, action, entity_type, entity_id, before_state, after_state, reason, created_at)
    VALUES (v_owner, 'RECIPE_UPDATED', 'menu_item', v_menu,
            json_build_object('inventory_item', 'Queso Amarillo', 'quantity', v_qty),
            json_build_object('inventory_item', 'Queso Amarillo', 'quantity', 1),
            '064 queso en Res Doble (Bola 8)', now());
    RAISE NOTICE '064: Hamburguesa Res Doble now deducts 1 Queso Amarillo';
END $$;

INSERT INTO schema_migrations (version, name, notes)
VALUES ('064', 'bola8_res_doble_cheese', 'Bola 8 only (venue.name): Res Doble recipe gets 1 Queso Amarillo.')
ON CONFLICT (version) DO NOTHING;

DO $done$ BEGIN RAISE NOTICE '064_bola8_res_doble_cheese: OK'; END $done$;

COMMIT;
