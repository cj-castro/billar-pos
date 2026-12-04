-- ============================================================================
-- 063_bola8_costs_portions.sql
-- BOLA 8 ONLY: product costs from its 2026 supplier invoices, and portion
-- control (Porcionar) for wings and the frozen bag products. Does nothing on
-- any other pool hall: the whole body runs only when settings 'venue.name' is
-- exactly 'Bola 8 Pool Club' (new installs default to 'Mi Billar').
--
-- Same result as the reviewed one-off scripts fix_bola8_costs.py and
-- setup_bola8_portions.py (tested on a copy of the bar data, 2026-12-04):
--   1. Beer bought by the case (caja x12 / x20 / x24) at the invoice case price.
--   2. Unit costs for soda, Marlboro Rojo, the house tequilas, burgers, bread,
--      jerky, sauces and seasonings; the wing box per kg. Shots and loose
--      cigarettes follow their bottle / box (inventory_conversions ratio).
--   3. Wing packs re-linked to the box at 700 g and 350 g (the 26 Nov link had
--      15 g and 21 g); one raw bag item per frozen product (grams, bought by
--      the paquete = 1 bag) with each serving linked as a pack of N grams.
--   4. Recipes: fries and Boneless orders deduct 2 packs of 150 g; the burgers,
--      Salchipulpos+Francesas and the Sampler 1 pack; Hamburguesa Pollo also
--      1 Tenders pack.
-- Prices are what was paid, taxes included. Past sales keep the cost they were
-- recorded at (no restatement). Stock is touched once: Papas Francesa and
-- Boneless go from 300 g orders to 150 g packs (x2, a CONVERSION_IN movement).
-- Every change writes an audit_log row (user = first active ADMIN, reason
-- names this migration), like the owner's Analitica -> Costos screen.
-- Products not found by exact name are skipped with a NOTICE, never an error.
-- Depends on: 062
-- ============================================================================

BEGIN;

DO $$ BEGIN
    IF NOT _applied('062') THEN RAISE EXCEPTION '062 must be applied before 063.'; END IF;
END $$;

-- ── Helpers (session-only, dropped at the end) ──────────────────────────────

CREATE FUNCTION pg_temp.b8_audit(p_owner varchar, p_action text, p_type text, p_id varchar,
                                 p_before jsonb, p_after jsonb, p_reason text) RETURNS void
LANGUAGE sql AS $f$
    INSERT INTO audit_log (user_id, action, entity_type, entity_id, before_state, after_state, reason, created_at)
    VALUES (p_owner, p_action, p_type, p_id, p_before::json, p_after::json, p_reason, now());
$f$;

CREATE FUNCTION pg_temp.b8_item(p_name text) RETURNS varchar
LANGUAGE sql STABLE AS $f$
    SELECT id FROM inventory_items WHERE name = p_name AND is_active IS TRUE ORDER BY created_at LIMIT 1;
$f$;

-- Cost per base unit, the way cost_svc.set_cost does it: first cost or a
-- correction; shots / loose items follow their bottle / box (on a first cost
-- only unpriced children are filled; on a correction they follow the parent).
CREATE FUNCTION pg_temp.b8_cost(p_owner varchar, p_item varchar, p_cost numeric, p_why text) RETURNS void
LANGUAGE plpgsql AS $f$
DECLARE
    v_before numeric; v_cost numeric := round(p_cost, 4); v_child numeric; r record;
BEGIN
    SELECT COALESCE(unit_cost_cents, 0) INTO v_before FROM inventory_items WHERE id = p_item;
    IF v_before = v_cost THEN RETURN; END IF;
    UPDATE inventory_items SET unit_cost_cents = v_cost, updated_at = now() WHERE id = p_item;
    PERFORM pg_temp.b8_audit(p_owner, CASE WHEN v_before <= 0 THEN 'INVENTORY_COST_SET' ELSE 'INVENTORY_COST_CORRECTED' END,
                             'inventory_item', p_item, jsonb_build_object('unit_cost_cents', v_before),
                             jsonb_build_object('unit_cost_cents', v_cost), '063 costos Bola 8; ' || p_why);
    FOR r IN SELECT c.to_item_id, c.ratio, COALESCE(c.loss_factor, 0) AS lf, COALESCE(ch.unit_cost_cents, 0) AS cb, ch.name
               FROM inventory_conversions c JOIN inventory_items ch ON ch.id = c.to_item_id
              WHERE c.from_item_id = p_item AND c.is_active IS TRUE LOOP
        CONTINUE WHEN r.ratio IS NULL OR r.ratio * (1 - r.lf) <= 0;
        v_child := round(v_cost / (r.ratio * (1 - r.lf)), 4);
        CONTINUE WHEN v_child <= 0 OR v_child = r.cb OR (v_before <= 0 AND r.cb > 0);
        UPDATE inventory_items SET unit_cost_cents = v_child, updated_at = now() WHERE id = r.to_item_id;
        PERFORM pg_temp.b8_audit(p_owner, CASE WHEN v_before <= 0 THEN 'INVENTORY_COST_SET' ELSE 'INVENTORY_COST_CORRECTED' END,
                                 'inventory_item', r.to_item_id, jsonb_build_object('unit_cost_cents', r.cb),
                                 jsonb_build_object('unit_cost_cents', v_child), '063 costos Bola 8; derivado de ' || p_item);
    END LOOP;
END $f$;

-- The price Reabastecer pre-fills (one purchase unit).
CREATE FUNCTION pg_temp.b8_purchase_price(p_owner varchar, p_item varchar, p_cents integer) RETURNS void
LANGUAGE plpgsql AS $f$
DECLARE v_before integer;
BEGIN
    SELECT purchase_cost_cents INTO v_before FROM inventory_items WHERE id = p_item;
    IF v_before IS NOT DISTINCT FROM p_cents THEN RETURN; END IF;
    UPDATE inventory_items SET purchase_cost_cents = p_cents, updated_at = now() WHERE id = p_item;
    PERFORM pg_temp.b8_audit(p_owner, 'INVENTORY_PURCHASE_PRICE_SET', 'inventory_item', p_item,
                             jsonb_build_object('purchase_cost_cents', v_before),
                             jsonb_build_object('purchase_cost_cents', p_cents), '063 costos Bola 8');
END $f$;

CREATE FUNCTION pg_temp.b8_purchase_unit(p_owner varchar, p_item varchar, p_unit text, p_pack numeric) RETURNS void
LANGUAGE plpgsql AS $f$
DECLARE v_unit text; v_pack numeric;
BEGIN
    SELECT purchase_unit_key, purchase_pack_size INTO v_unit, v_pack FROM inventory_items WHERE id = p_item;
    IF v_unit IS NOT DISTINCT FROM p_unit AND v_pack = p_pack THEN RETURN; END IF;
    UPDATE inventory_items SET purchase_unit_key = p_unit, purchase_pack_size = p_pack, updated_at = now() WHERE id = p_item;
    PERFORM pg_temp.b8_audit(p_owner, 'INVENTORY_PURCHASE_UNIT_SET', 'inventory_item', p_item,
                             jsonb_build_object('purchase_unit_key', v_unit, 'purchase_pack_size', v_pack),
                             jsonb_build_object('purchase_unit_key', p_unit, 'purchase_pack_size', p_pack), '063 costos Bola 8');
END $f$;

-- A pack of p_grams cut from p_raw, the way portion_svc.link_portion does it.
CREATE FUNCTION pg_temp.b8_link(p_owner varchar, p_pack varchar, p_raw varchar, p_grams numeric) RETURNS void
LANGUAGE plpgsql AS $f$
DECLARE v_src varchar; v_size numeric; v_raw_unit text;
BEGIN
    SELECT portion_source_id, portion_size INTO v_src, v_size FROM inventory_items WHERE id = p_pack;
    IF v_src IS NOT DISTINCT FROM p_raw AND v_size = p_grams THEN RETURN; END IF;
    SELECT base_unit_key INTO v_raw_unit FROM inventory_items WHERE id = p_raw;
    UPDATE inventory_items
       SET portion_source_id = p_raw, portion_size = p_grams,
           portion_unit_key = CASE WHEN v_raw_unit IN ('litro', 'ml') THEN 'ml' ELSE 'gramo' END,
           base_unit_key = 'paquete', unit = 'paquete', stock_nature = 'PORTION', updated_at = now()
     WHERE id = p_pack;
    UPDATE inventory_items SET stock_nature = 'BULK', updated_at = now()
     WHERE id = p_raw AND COALESCE(stock_nature, 'SIMPLE') = 'SIMPLE';
    PERFORM pg_temp.b8_audit(p_owner, 'INVENTORY_PORTION_LINK', 'inventory_item', p_pack,
                             jsonb_build_object('portion_source_id', v_src, 'portion_size', v_size),
                             jsonb_build_object('portion_source_id', p_raw, 'portion_size', p_grams),
                             '063 control de porciones Bola 8');
END $f$;

-- ── Bola 8 data ─────────────────────────────────────────────────────────────

DO $$
DECLARE
    v_owner varchar; v_item varchar; v_raw varchar; v_menu varchar; v_row varchar; v_qty numeric;
    v_box varchar; v_cost numeric; r record; n_skip integer := 0;
    v_prev_size numeric; v_stock numeric;
BEGIN
    IF COALESCE((SELECT value FROM settings WHERE key = 'venue.name'), '') <> 'Bola 8 Pool Club' THEN
        RAISE NOTICE '063: not Bola 8 Pool Club, nothing to do';
        RETURN;
    END IF;
    SELECT id INTO v_owner FROM users WHERE role = 'ADMIN' AND is_active IS TRUE ORDER BY created_at LIMIT 1;

    -- 1. Beer by the case: (name, bottles per case, case price in pesos or NULL = keep cost)
    FOR r IN SELECT * FROM (VALUES
        ('Bohemia Clara', 12, 208.00), ('Bohemia Oscura', 12, 208.00), ('Bohemia Cristal', 12, 217.50),
        ('Corona', 24, 329.00), ('Pacifico', 24, 349.00), ('Victoria', 24, 329.00),
        ('Indio', 20, 277.00), ('Tecate', 20, 277.00), ('Tecate Light', 20, 277.00),
        ('Ultra', 24, 365.00), ('XX Ambar', 20, 300.00), ('XX Lager', 20, 300.00),
        ('Heineken 0.0', 24, 335.00), ('Heineken', 24, NULL::numeric)
    ) AS t(name, pack, price) LOOP
        v_item := pg_temp.b8_item(r.name);
        IF v_item IS NULL THEN n_skip := n_skip + 1; RAISE NOTICE '063: skipped %, not found', r.name; CONTINUE; END IF;
        PERFORM pg_temp.b8_purchase_unit(v_owner, v_item, 'caja', r.pack);
        IF r.price IS NOT NULL THEN
            PERFORM pg_temp.b8_cost(v_owner, v_item, r.price * 100 / r.pack, 'caja x' || r.pack || ' a $' || r.price);
            PERFORM pg_temp.b8_purchase_price(v_owner, v_item, (r.price * 100)::integer);
        END IF;
    END LOOP;

    -- 2. Wing box: $1,100 per box of 15 kg (unit and size already on the product).
    v_box := pg_temp.b8_item('Caja Alitas Congeladas');
    IF v_box IS NOT NULL THEN
        PERFORM pg_temp.b8_cost(v_owner, v_box, 110000.0 / COALESCE((SELECT NULLIF(purchase_pack_size, 0) FROM inventory_items WHERE id = v_box), 1),
                                'caja de alitas $1100');
        PERFORM pg_temp.b8_purchase_price(v_owner, v_box, 110000);
    ELSE n_skip := n_skip + 1; RAISE NOTICE '063: skipped Caja Alitas Congeladas, not found';
    END IF;

    -- 3. Cost per POS unit = price / units: (name, price in pesos, units in that price)
    FOR r IN SELECT * FROM (VALUES
        ('Coca Cola', 588.00, 32), ('Coca Light', 483.00, 24), ('Fresca', 21.33, 1), ('Sprite', 21.33, 1),
        ('Fanta', 21.33, 1), ('Marlboro Rojo', 960.00, 10), ('Tequila Blanco Bottle', 293.00, 1),
        ('Tequila Cristalino Bottle', 655.00, 1), ('Carne Hamburguesa', 70.00, 1), ('Queso Amarillo', 200.00, 16),
        ('Carne Seca', 62.00, 1), ('Pan Hamburguesa', 69.00, 8), ('Pan HotDog', 35.00, 8),
        ('Buffalo', 213.00, 30), ('BBQ', 233.00, 30), ('Mango Habanero', 330.00, 30), ('Hot Bbq', 285.00, 30),
        ('Tamarindo Habanero', 430.00, 30), ('Aderezo Ranch', 260.00, 30), ('Aderezo Catsup', 150.00, 30),
        ('Lemon Pepper', 159.00, 20), ('Parmesano', 125.00, 20), ('Queso Extra', 101.00, 10)
    ) AS t(name, price, units) LOOP
        v_item := pg_temp.b8_item(r.name);
        IF v_item IS NULL THEN n_skip := n_skip + 1; RAISE NOTICE '063: skipped %, not found', r.name; CONTINUE; END IF;
        v_cost := round(r.price * 100 / r.units, 4);
        PERFORM pg_temp.b8_cost(v_owner, v_item, v_cost, '$' || r.price || ' / ' || r.units);
        -- Reabastecer pre-fills this price; per POS unit when bought by the unit.
        IF (SELECT purchase_unit_key IS NULL OR purchase_unit_key = base_unit_key FROM inventory_items WHERE id = v_item) THEN
            PERFORM pg_temp.b8_purchase_price(v_owner, v_item, round(v_cost)::integer);
        END IF;
    END LOOP;

    -- 4. Wing packs from the box: 700 g and 350 g (menu), raw weight + 12% loss.
    IF v_box IS NOT NULL THEN
        FOR r IN SELECT * FROM (VALUES ('Alitas 700gr', 700), ('Alitas 300gr', 350)) AS t(name, grams) LOOP
            v_item := pg_temp.b8_item(r.name);
            IF v_item IS NULL THEN n_skip := n_skip + 1; RAISE NOTICE '063: skipped %, not found', r.name; CONTINUE; END IF;
            PERFORM pg_temp.b8_link(v_owner, v_item, v_box, r.grams);
            PERFORM pg_temp.b8_cost(v_owner, v_item, 110000.0 / 15000 * r.grams / 0.88, r.grams || ' g de la caja + 12% merma');
        END LOOP;
    END IF;

    -- 5. Frozen bags: (serving = pack, raw bag item, grams per bag, grams per pack, bag price in pesos)
    FOR r IN SELECT * FROM (VALUES
        ('Boneless', 'Boneless Tyson (bolsa)', 2500, 150, 360.00, 2),
        ('Papas Francesa', 'Papa 1/4 lisa (bolsa)', 2300, 150, 140.00, 2),
        ('Papas Gajo', 'Papa gajo (bolsa)', 2300, 300, 155.00, 1),
        ('Aros de Cebolla', 'Aros de cebolla (bolsa)', 910, 150, 106.00, 1),
        ('Tiras de Camote', 'Papa camote (bolsa)', 1300, 300, 170.00, 1),
        ('Dedos de Queso', 'Dedos de queso (bolsa)', 1810, 34, 314.00, 1),
        ('Tenders', 'Tender empanizado (bolsa)', 2000, 300, 296.00, 1)
    ) AS t(serving, raw_name, bag_g, pack_g, price, orders_to_packs) LOOP
        v_item := pg_temp.b8_item(r.serving);
        IF v_item IS NULL THEN n_skip := n_skip + 1; RAISE NOTICE '063: skipped %, not found', r.serving; CONTINUE; END IF;
        -- The bag the pack is already cut from wins over the name (a renamed bag is reused).
        SELECT s.id INTO v_raw FROM inventory_items p JOIN inventory_items s ON s.id = p.portion_source_id
         WHERE p.id = v_item AND s.is_active IS TRUE AND s.base_unit_key = 'gramo';
        IF v_raw IS NULL THEN v_raw := pg_temp.b8_item(r.raw_name); END IF;
        IF v_raw IS NULL THEN
            IF EXISTS (SELECT 1 FROM inventory_items WHERE name = r.raw_name) THEN
                n_skip := n_skip + 1; RAISE NOTICE '063: skipped %, "%" exists but is inactive', r.serving, r.raw_name; CONTINUE;
            END IF;
            v_raw := gen_random_uuid()::text;
            INSERT INTO inventory_items (id, name, unit, base_unit_key, category, item_type, stock_quantity,
                                         low_stock_threshold, unit_cost_cents, purchase_unit_key, purchase_pack_size,
                                         is_active, stock_nature, created_at, updated_at)
            VALUES (v_raw, r.raw_name, 'gramo', 'gramo', 'food', 'STANDARD', 0, 0, 0, 'paquete', r.bag_g,
                    TRUE, 'SIMPLE', now(), now());
            PERFORM pg_temp.b8_audit(v_owner, 'INVENTORY_ITEM_CREATED', 'inventory_item', v_raw, NULL,
                                     jsonb_build_object('name', r.raw_name, 'base_unit_key', 'gramo',
                                                        'purchase_unit_key', 'paquete', 'purchase_pack_size', r.bag_g),
                                     '063 control de porciones Bola 8');
        END IF;
        PERFORM pg_temp.b8_purchase_unit(v_owner, v_raw, 'paquete', r.bag_g);
        PERFORM pg_temp.b8_cost(v_owner, v_raw, r.price * 100 / r.bag_g, 'bolsa de ' || r.bag_g || ' g a $' || r.price);
        PERFORM pg_temp.b8_purchase_price(v_owner, v_raw, (r.price * 100)::integer);
        SELECT portion_size INTO v_prev_size FROM inventory_items WHERE id = v_item;
        PERFORM pg_temp.b8_link(v_owner, v_item, v_raw, r.pack_g);
        PERFORM pg_temp.b8_cost(v_owner, v_item, r.price * 100 * r.pack_g / r.bag_g, 'paquete de ' || r.pack_g || ' g');
        -- Fries and Boneless were counted in 300 g orders; they are now 150 g
        -- packs, so the same freezer holds twice as many. Without this an order
        -- (2 packs) would run out at half the real stock and block sales (burgers
        -- too). Recorded as a CONVERSION_IN movement: a unit change, not a gain,
        -- so it stays out of the shrinkage report. Only on the first link.
        IF r.orders_to_packs > 1 AND v_prev_size IS DISTINCT FROM r.pack_g AND v_owner IS NOT NULL THEN
            SELECT stock_quantity INTO v_stock FROM inventory_items WHERE id = v_item FOR UPDATE;
            IF v_stock > 0 THEN
                UPDATE inventory_items SET stock_quantity = v_stock * r.orders_to_packs, updated_at = clock_timestamp()
                 WHERE id = v_item;
                INSERT INTO inventory_movements (id, inventory_item_id, event_type, quantity_delta, quantity_after,
                                                 reason, performed_by, created_at)
                VALUES (gen_random_uuid()::varchar, v_item, 'CONVERSION_IN', v_stock * (r.orders_to_packs - 1),
                        v_stock * r.orders_to_packs,
                        '063: ' || v_stock || ' ordenes de 300 g = ' || v_stock * r.orders_to_packs || ' paquetes de 150 g',
                        v_owner, clock_timestamp());
            END IF;
        END IF;
    END LOOP;

    -- 6. Recipes. Sales deduct packs; the unit label of every linked pack follows.
    UPDATE insumos_base ib SET deduction_unit_key = 'paquete'
      FROM inventory_items ii
     WHERE ii.id = ib.inventory_item_id AND ii.portion_source_id IS NOT NULL AND ib.deduction_unit_key <> 'paquete';
    FOR r IN SELECT * FROM (VALUES
        ('Papas Francesa', 'Papas Francesa', 2), ('Hamburguesa Res', 'Papas Francesa', 1),
        ('Hamburguesa Res Doble', 'Papas Francesa', 1), ('Hamburguesa Pollo', 'Papas Francesa', 1),
        ('Hamburguesa Pollo', 'Tenders', 1), ('Salchipulpos+Francesas', 'Papas Francesa', 1),
        ('Boneless', 'Boneless', 2), ('Sampler', 'Boneless', 1)
    ) AS t(menu, item, qty) LOOP
        SELECT id INTO v_menu FROM menu_items WHERE name = r.menu AND is_active IS TRUE ORDER BY id LIMIT 1;
        v_item := pg_temp.b8_item(r.item);
        IF v_menu IS NULL OR v_item IS NULL THEN
            n_skip := n_skip + 1; RAISE NOTICE '063: skipped recipe % -> %, not found', r.menu, r.item; CONTINUE;
        END IF;
        SELECT id, quantity INTO v_row, v_qty FROM insumos_base WHERE menu_item_id = v_menu AND inventory_item_id = v_item;
        CONTINUE WHEN v_row IS NOT NULL AND v_qty = r.qty;
        IF v_row IS NULL THEN
            INSERT INTO insumos_base (id, menu_item_id, inventory_item_id, quantity, deduction_unit_key, notes, created_at)
            VALUES (gen_random_uuid()::text, v_menu, v_item, r.qty,
                    (SELECT base_unit_key FROM inventory_items WHERE id = v_item), '063 control de porciones Bola 8', now());
        ELSE
            UPDATE insumos_base SET quantity = r.qty WHERE id = v_row;
        END IF;
        PERFORM pg_temp.b8_audit(v_owner, 'RECIPE_UPDATED', 'menu_item', v_menu,
                                 jsonb_build_object('inventory_item', r.item, 'quantity', v_qty),
                                 jsonb_build_object('inventory_item', r.item, 'quantity', r.qty),
                                 '063 control de porciones Bola 8');
        v_row := NULL; v_qty := NULL;
    END LOOP;

    RAISE NOTICE '063: Bola 8 costs and portions applied (% skipped)', n_skip;
END $$;

DROP FUNCTION pg_temp.b8_link(varchar, varchar, varchar, numeric);
DROP FUNCTION pg_temp.b8_purchase_unit(varchar, varchar, text, numeric);
DROP FUNCTION pg_temp.b8_purchase_price(varchar, varchar, integer);
DROP FUNCTION pg_temp.b8_cost(varchar, varchar, numeric, text);
DROP FUNCTION pg_temp.b8_item(text);
DROP FUNCTION pg_temp.b8_audit(varchar, text, text, varchar, jsonb, jsonb, text);

INSERT INTO schema_migrations (version, name, notes)
VALUES ('063', 'bola8_costs_portions', 'Bola 8 only (venue.name): invoice costs, wing/bag portion packs, recipes.')
ON CONFLICT (version) DO NOTHING;

DO $done$ BEGIN RAISE NOTICE '063_bola8_costs_portions: OK'; END $done$;

COMMIT;
