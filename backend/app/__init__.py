"""billar-pos Flask application factory — inventory v2.

Migration strategy, in two halves:

  STEP 1..26   Legacy DDL embedded below, run by `flask init-db`. Idempotent SQL
               (IF NOT EXISTS, DO $$ blocks). Errors are SWALLOWED by run() so a
               bad step can never stop the POS booting. Frozen -- add nothing.

  027 onward   Versioned .sql files in migrations/sql, applied by
               `flask apply-migrations` (app/migrations_runner.py) in the order
               given by migrations/sql/manifest.txt. Each file is one
               transaction with its own assertions, so it either fully applies
               or fully rolls back.

The entrypoint runs init-db, then seed.py, then apply-migrations, in that order.
init-db must go first because STEP 16 feeds insumos_base from the legacy recipe
table that migration 029b later retires.
"""
import logging
import click
from flask import Flask
from .config import Config
from .extensions import db, migrate, jwt, socketio, cors, limiter
from .migrations_runner import register_migration_commands


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    logging.basicConfig(
        level=getattr(logging, app.config['LOG_LEVEL'], logging.INFO),
        format='%(asctime)s %(levelname)s %(name)s %(message)s'
    )

    db.init_app(app)
    migrate.init_app(app, db)
    jwt.init_app(app)
    cors.init_app(app, resources={r"/api/*": {"origins": "*"}})
    limiter.init_app(app)
    socketio.init_app(app)

    # ── Blueprints ────────────────────────────────────────────────────────────
    from .api.auth import auth_bp
    from .api.resources import resources_bp
    from .api.tickets import tickets_bp
    from .api.queue import queue_bp
    from .api.inventory import inventory_bp
    from .api.reports import reports_bp
    from .api.menu import menu_bp
    from .api.users import users_bp
    from .api.waiting_list import waiting_list_bp
    from .api.cash_session import cash_bp
    from .api.safe import safe_bp
    from .api.suppliers import suppliers_bp
    from .api.settings import settings_bp, venue_bp
    from .api.promotions import promotions_bp
    from .api.analytics import analytics_bp
    from .api.home import home_bp
    from .api.license import license_bp, license_guard
    from .api.loyalty import loyalty_bp
    from .api.team_bonus import team_bonus_bp

    app.register_blueprint(auth_bp,          url_prefix='/api/v1/auth')
    app.register_blueprint(resources_bp,     url_prefix='/api/v1/resources')
    app.register_blueprint(tickets_bp,       url_prefix='/api/v1/tickets')
    app.register_blueprint(queue_bp,         url_prefix='/api/v1/queue')
    app.register_blueprint(inventory_bp,     url_prefix='/api/v1/inventory')
    app.register_blueprint(reports_bp,       url_prefix='/api/v1/reports')
    app.register_blueprint(menu_bp,          url_prefix='/api/v1/menu')
    app.register_blueprint(users_bp,         url_prefix='/api/v1/users')
    app.register_blueprint(waiting_list_bp,  url_prefix='/api/v1/waiting-list')
    app.register_blueprint(cash_bp,          url_prefix='/api/v1/cash')
    app.register_blueprint(safe_bp,          url_prefix='/api/v1/safe')
    app.register_blueprint(suppliers_bp,     url_prefix='/api/v1/suppliers')
    app.register_blueprint(settings_bp,      url_prefix='/api/v1/settings')
    app.register_blueprint(venue_bp,         url_prefix='/api/v1/venue')
    app.register_blueprint(promotions_bp,    url_prefix='/api/v1/promotions')
    app.register_blueprint(analytics_bp,     url_prefix='/api/v1/analytics')
    app.register_blueprint(home_bp,          url_prefix='/api/v1/home')
    app.register_blueprint(license_bp,       url_prefix='/api/v1/license')
    app.register_blueprint(loyalty_bp,       url_prefix='/api/v1/loyalty')
    app.register_blueprint(team_bonus_bp,    url_prefix='/api/v1/team-bonus')

    # License enforcement (read-only / locked). No switch turns it off: see
    # app/api/license.py for what each stage refuses and what stays allowed.
    app.before_request(license_guard)

    # A release without the owner's public key cannot verify any code: every
    # install would count as unlicensed and restart its activation. Say so
    # loudly, but never fail startup (a paying bar must keep working).
    from .services import license_key
    if not license_key.PUBLIC_KEYS:
        logging.getLogger(__name__).error(
            'license: no public key configured; every install will be unlicensed')

    from .sockets import events  # noqa: F401

    # ── CLI: init-db ──────────────────────────────────────────────────────────
    @app.cli.command('init-db')
    def init_db():
        """Create/migrate all tables. Safe to run on every startup (idempotent)."""
        from sqlalchemy import text
        from sqlalchemy.exc import ProgrammingError, OperationalError

        # Phrases that indicate a no-op / already-applied migration (safe to skip)
        _IDEMPOTENT_PHRASES = (
            'already exists', 'does not exist', 'duplicate key', 'already has',
        )

        def run(sql, label=''):
            """Execute one SQL statement with smart error handling.

            Truly idempotent errors (already exists, does not exist) are swallowed
            with a debug note. Structural errors (wrong type, constraint violation,
            syntax error) are logged as warnings so ops can act on them. We never
            raise here — a failed migration step must not crash the whole startup.
            """
            try:
                db.session.execute(text(sql))
                db.session.commit()
            except (ProgrammingError, OperationalError) as exc:
                db.session.rollback()
                msg = str(exc).lower()
                tag = f' [{label}]' if label else ''
                if any(p in msg for p in _IDEMPOTENT_PHRASES):
                    print(f'  ✓ Already applied{tag}')
                else:
                    print(f'⚠️  Migration WARNING{tag}: {exc}')
            except Exception as exc:
                db.session.rollback()
                tag = f' [{label}]' if label else ''
                print(f'⚠️  Migration skipped{tag}: {exc}')

        # ── STEP 1: Pre-create renames (must run before db.create_all) ────────
        # Rename stock_movements → inventory_movements so SQLAlchemy sees the
        # correct table name when it skips create for existing tables.
        run("""
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.tables
                WHERE table_schema='public' AND table_name='stock_movements'
              ) AND NOT EXISTS (
                SELECT 1 FROM information_schema.tables
                WHERE table_schema='public' AND table_name='inventory_movements'
              ) THEN
                ALTER TABLE stock_movements RENAME TO inventory_movements;
              END IF;
            END $$;
        """, 'rename stock_movements→inventory_movements')

        # ── STEP 2: Import models and create any missing tables ───────────────
        from .models import (  # noqa: F401
            User, Resource, PoolTableConfig,
            Ticket, TicketLineItem, LineItemModifier, LineItemPromotion, PoolTimerSession,
            MenuCategory, MenuItem, ModifierGroup, MenuItemModifierGroup, Modifier,
            UnitCatalog, InventoryItem, InventoryMovement, StockMovement,
            InsumoBase, MenuItemIngredient, ModifierInventoryRule, SaleItemCost,
            OpenCigaretteBox, Promotion, AuditLog, CashSession, Expense, TipDistributionConfig,
            Supplier, PrintJob,
        )
        from .models.waiting_list import WaitingListEntry  # noqa: F401
        from .models.token_blocklist import TokenBlocklist  # noqa: F401
        from .models.loyalty import LoyaltyRewardLink, TicketLoyaltyRedemption, LoyaltyOutbox  # noqa: F401

        # Creates new tables; skips existing ones (unit_catalog, insumos_base,
        # sale_item_costs, inventory_movements are created here on fresh installs).
        db.create_all()

        # ── STEP 3: Ticket table columns (pre-existing migrations) ────────────
        for stmt in [
            "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS customer_name VARCHAR(200)",
            "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS tip_cents INTEGER DEFAULT 0",
            "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS was_reopened BOOLEAN DEFAULT FALSE",
            "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS reopened_at TIMESTAMP WITH TIME ZONE",
            "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS reopened_by VARCHAR(36)",
            "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS manual_discount_pct INTEGER DEFAULT 0",
            "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS edited_after_close BOOLEAN DEFAULT FALSE",
            "ALTER TABLE ticket_line_items ADD COLUMN IF NOT EXISTS cost_snapshot_cents INTEGER DEFAULT NULL",
            "ALTER TABLE ticket_line_items ADD COLUMN IF NOT EXISTS needs_reprint BOOLEAN DEFAULT FALSE",
            "ALTER TABLE modifier_groups ADD COLUMN IF NOT EXISTS allow_multiple BOOLEAN DEFAULT FALSE",
        ]:
            run(stmt)

        # ── STEP 4: inventory_items — legacy columns that seed-beer still needs ─
        for stmt in [
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS category VARCHAR(50) DEFAULT 'other'",
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS shots_per_bottle INTEGER",
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS yields_item_id VARCHAR(36)",
        ]:
            run(stmt)

        # ── STEP 5: inventory_items — inventory v2 new columns ────────────────
        for stmt in [
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS sku VARCHAR(100)",
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS supplier VARCHAR(150)",
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS base_unit_key VARCHAR(50)",
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS purchase_unit_key VARCHAR(50)",
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS purchase_pack_size NUMERIC(12,4) DEFAULT 1",
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE",
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT NOW()",
            "ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW()",
        ]:
            run(stmt)

        # ── STEP 6: Rename quantity → stock_quantity (idempotent) ────────────
        run("""
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name='inventory_items' AND column_name='quantity'
              ) THEN
                ALTER TABLE inventory_items RENAME COLUMN quantity TO stock_quantity;
              END IF;
            END $$;
        """, 'rename quantity→stock_quantity')

        # ── STEP 7: Rename cost_cents → unit_cost_cents (idempotent) ─────────
        run("""
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name='inventory_items' AND column_name='cost_cents'
              ) THEN
                ALTER TABLE inventory_items RENAME COLUMN cost_cents TO unit_cost_cents;
              END IF;
            END $$;
        """, 'rename cost_cents→unit_cost_cents')

        # ── STEP 8: Change stock_quantity / low_stock_threshold to NUMERIC ───
        run("""
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name='inventory_items' AND column_name='stock_quantity'
                  AND data_type='integer'
              ) THEN
                ALTER TABLE inventory_items
                  ALTER COLUMN stock_quantity TYPE NUMERIC(12,4);
              END IF;
            END $$;
        """, 'stock_quantity INTEGER→NUMERIC')

        run("""
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name='inventory_items' AND column_name='low_stock_threshold'
                  AND data_type='integer'
              ) THEN
                ALTER TABLE inventory_items
                  ALTER COLUMN low_stock_threshold TYPE NUMERIC(12,4);
              END IF;
            END $$;
        """, 'low_stock_threshold INTEGER→NUMERIC')

        # ── STEP 9: inventory_movements — new columns (post-rename) ──────────
        for stmt in [
            "ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS quantity_after NUMERIC(12,4)",
            "ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS unit_cost_cents INTEGER",
            "ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS purchase_quantity NUMERIC(12,4)",
            "ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS purchase_unit_key VARCHAR(50)",
            "ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS purchase_cost_cents INTEGER",
        ]:
            run(stmt)

        # Change quantity_delta from INTEGER to NUMERIC (idempotent)
        run("""
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name='inventory_movements' AND column_name='quantity_delta'
                  AND data_type='integer'
              ) THEN
                ALTER TABLE inventory_movements
                  ALTER COLUMN quantity_delta TYPE NUMERIC(12,4);
              END IF;
            END $$;
        """, 'quantity_delta INTEGER→NUMERIC')

        # ── STEP 10: modifier_inventory_rules quantity → NUMERIC ──────────────
        run("""
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name='modifier_inventory_rules' AND column_name='quantity'
                  AND data_type='integer'
              ) THEN
                ALTER TABLE modifier_inventory_rules
                  ALTER COLUMN quantity TYPE NUMERIC(12,4);
              END IF;
            END $$;
        """, 'modifier_inventory_rules.quantity INTEGER→NUMERIC')

        # Legacy table: also migrate to NUMERIC for consistency
        run("""
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name='menu_item_ingredients' AND column_name='quantity'
                  AND data_type='integer'
              ) THEN
                ALTER TABLE menu_item_ingredients
                  ALTER COLUMN quantity TYPE NUMERIC(12,4);
              END IF;
            END $$;
        """, 'menu_item_ingredients.quantity INTEGER→NUMERIC')

        # ── STEP 11: Unique constraint on inventory_items.sku ─────────────────
        run("""
            DO $$
            BEGIN
              IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname='uq_inventory_items_sku' AND conrelid='inventory_items'::regclass
              ) THEN
                ALTER TABLE inventory_items
                  ADD CONSTRAINT uq_inventory_items_sku UNIQUE (sku);
              END IF;
            END $$;
        """, 'uq_inventory_items_sku')

        # ── STEP 11b: Ticket / waitlist integrity invariants (Tier-1 fixes) ───
        # Enforce at the DB level the rules the application now also enforces:
        #   - At most one OPEN ticket per resource_id
        #   - An OPEN ticket must have a resource_id
        #   - At most one active waiting-list entry per floor_ticket_id /
        #     assigned_ticket_id (active = WAITING or SEATED)
        # These are the structural backstops for findings F-1, F-3, F-8 and F-9.
        # A ticket whose bill was requested ("cuenta solicitada") does not hold
        # the table any more: a pool table is freed for the next group (065).
        # Same name and definition as migration 065, so a restart never brings
        # back the stricter rule.
        run("""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_tickets_open_per_resource
            ON tickets (resource_id)
            WHERE status = 'OPEN' AND payment_requested IS NOT TRUE
        """, 'uq_tickets_open_per_resource')

        run("""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_waiting_list_floor_ticket_active
            ON waiting_list (floor_ticket_id)
            WHERE status IN ('WAITING', 'SEATED') AND floor_ticket_id IS NOT NULL
        """, 'uq_waiting_list_floor_ticket_active')

        run("""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_waiting_list_assigned_ticket_active
            ON waiting_list (assigned_ticket_id)
            WHERE status IN ('WAITING', 'SEATED') AND assigned_ticket_id IS NOT NULL
        """, 'uq_waiting_list_assigned_ticket_active')

        run("""
            DO $$
            BEGIN
              IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'chk_open_ticket_has_resource'
                  AND conrelid = 'tickets'::regclass
              ) THEN
                ALTER TABLE tickets
                  ADD CONSTRAINT chk_open_ticket_has_resource
                  CHECK ((status <> 'OPEN') OR (resource_id IS NOT NULL))
                  NOT VALID;
                ALTER TABLE tickets VALIDATE CONSTRAINT chk_open_ticket_has_resource;
              END IF;
            END $$;
        """, 'chk_open_ticket_has_resource')

        # ── STEP 11c: Repair waitlist entries silently flipped ASSIGNED→CANCELLED
        # by the old _close_linked_waiting_entry filter. Restores any entry whose
        # latest WAITLIST_CLEAR_ON_TICKET_END audit row shows the bad transition
        # and which is still CANCELLED. Idempotent (no-op once repaired).
        run("""
            UPDATE waiting_list w
               SET status = 'ASSIGNED'
             WHERE w.status = 'CANCELLED'
               AND EXISTS (
                 SELECT 1 FROM audit_log a
                  WHERE a.entity_id = w.id
                    AND a.action = 'WAITLIST_CLEAR_ON_TICKET_END'
                    AND a.before_state->>'status' = 'ASSIGNED'
                    AND a.after_state->>'status' = 'CANCELLED'
               )
        """, 'repair waitlist ASSIGNED→CANCELLED rewrites')

        # ── STEP 11d: Performance indexes on hot query paths ──────────────────
        for idx_sql, label in [
            ("CREATE INDEX IF NOT EXISTS idx_tickets_status "
             "ON tickets (status)",                                   'idx_tickets_status'),
            ("CREATE INDEX IF NOT EXISTS idx_tickets_resource_status "
             "ON tickets (resource_id, status)",                      'idx_tickets_resource_status'),
            ("CREATE INDEX IF NOT EXISTS idx_tli_ticket_status "
             "ON ticket_line_items (ticket_id, status)",              'idx_tli_ticket_status'),
            ("CREATE INDEX IF NOT EXISTS idx_pts_ticket_endtime "
             "ON pool_timer_sessions (ticket_id, end_time)",          'idx_pts_ticket_endtime'),
            ("CREATE INDEX IF NOT EXISTS idx_audit_entity "
             "ON audit_log (entity_type, entity_id)",                 'idx_audit_entity'),
            ("CREATE INDEX IF NOT EXISTS idx_wl_status "
             "ON waiting_list (status)",                              'idx_wl_status'),
            ("CREATE UNIQUE INDEX IF NOT EXISTS uq_cash_sessions_open "
             "ON cash_sessions (status) WHERE status = 'OPEN'",       'uq_cash_sessions_open'),
            # token_blocklist.jti already has a unique index from the model definition;
            # add a separate index for expired-row cleanup queries
            ("CREATE INDEX IF NOT EXISTS idx_token_blocklist_created "
             "ON token_blocklist (created_at)",                       'idx_token_blocklist_created'),
        ]:
            run(idx_sql, label)

        db.session.commit()

        # ── STEP 12: Seed unit_catalog ────────────────────────────────────────
        print('  → Seeding unit catalog...')
        seed_units = [
            ('pieza',     'Pieza',      'Piece'),
            ('porcion',   'Porción',    'Serving'),
            ('botella',   'Botella',    'Bottle'),
            ('lata',      'Lata',       'Can'),
            ('caballito', 'Caballito',  'Shot'),
            ('six_pack',  'Six Pack',   'Six Pack'),
            ('caja',      'Caja',       'Case'),
            ('barril',    'Barril',     'Keg'),
            ('ml',        'Mililitro',  'Milliliter'),
            ('litro',     'Litro',      'Liter'),
            ('gramo',     'Gramo',      'Gram'),
            ('kilogramo', 'Kilogramo',  'Kilogram'),
            ('frasco',    'Frasco',     'Jar'),
            ('charola',   'Charola',    'Tray'),
            ('onza',      'Onza',       'Oz'),
            ('taza',      'Taza',       'Cup'),
        ]
        for key, es, en in seed_units:
            run(
                f"INSERT INTO unit_catalog (key, name_es, name_en, active) "
                f"VALUES ('{key}', '{es}', '{en}', TRUE) "
                f"ON CONFLICT (key) DO NOTHING",
                f'seed unit {key}'
            )

        # ── STEP 13: Backfill base_unit_key from legacy unit column ───────────
        # Mapping: old free-text unit → unit_catalog.key
        #
        # Matching is lower(btrim(unit)), not '=', because the legacy 'unit'
        # column is hand-typed and carries the same trailing-space and casing
        # damage that migration 027b had to clean out of the name columns.
        #
        # The mass/volume rows are NOT optional. Migration 034 introduced items
        # stocked in grams (Ranch, salchicha) and ml. Without a mapping they hit
        # the fallback and become 'pieza' -- and then 300 grams of sauce reads as
        # 300 pieces of sauce, silently, forever. Every unit_catalog key seeded in
        # STEP 12 needs at least one route into it.
        unit_map = {
            # English
            'bottle':   'botella',
            'shot':     'caballito',
            'can':      'lata',
            'serving':  'porcion',
            'servings': 'porcion',
            'portion':  'porcion',
            'ramekin':  'porcion',
            'ml':       'ml',
            'milliliter': 'ml',
            'l':        'litro',
            'liter':    'litro',
            'litre':    'litro',
            'g':        'gramo',
            'gr':       'gramo',
            'gram':     'gramo',
            'grams':    'gramo',
            'kg':       'kilogramo',
            'kilo':     'kilogramo',
            'kilogram': 'kilogramo',
            'lb':       'kilogramo',
            'oz':       'onza',
            'ounce':    'onza',
            'cup':      'taza',
            'jar':      'frasco',
            'tray':     'charola',
            'case':     'caja',
            'box':      'caja',
            'keg':      'barril',
            'six pack': 'six_pack',
            'six_pack': 'six_pack',
            'sixpack':  'six_pack',
            'piece':    'pieza',
            'pieces':   'pieza',
            'unit':     'pieza',
            'pz':       'pieza',
            'pcs':      'pieza',
            # Spanish variants (entered by managers manually)
            'botella':    'botella',
            'caballito':  'caballito',
            'lata':       'lata',
            'porcion':    'porcion',
            'porción':    'porcion',
            'racion':     'porcion',
            'ración':     'porcion',
            'pieza':      'pieza',
            'gramo':      'gramo',
            'gramos':     'gramo',
            'kilogramo':  'kilogramo',
            'kilogramos': 'kilogramo',
            'litro':      'litro',
            'litros':     'litro',
            'mililitro':  'ml',
            'onza':       'onza',
            'taza':       'taza',
            'frasco':     'frasco',
            'charola':    'charola',
            'caja':       'caja',
            'barril':     'barril',
        }
        for old_val, new_key in unit_map.items():
            run(
                f"UPDATE inventory_items "
                f"SET base_unit_key = '{new_key}' "
                f"WHERE base_unit_key IS NULL "
                f"AND lower(btrim(unit)) = '{old_val}'",
                f'backfill unit {old_val}→{new_key}'
            )

        # Fallback: any unmapped unit value → 'pieza'.
        # Announce it. A silent default here is how a gram-tracked item turns
        # into a piece-tracked item without anyone noticing, so print exactly
        # which unit strings were unrecognised and add them to unit_map above.
        try:
            _unmapped = db.session.execute(text("""
                SELECT DISTINCT COALESCE(NULLIF(btrim(unit), ''), '(empty)')
                  FROM inventory_items WHERE base_unit_key IS NULL
            """)).scalars().all()
            if _unmapped:
                print(f"⚠️  STEP 13: unmapped unit values defaulting to 'pieza': "
                      f"{', '.join(sorted(_unmapped))}")
                print("           Add them to unit_map if any is a mass/volume unit.")
        except Exception as exc:  # noqa: BLE001
            db.session.rollback()
            print(f'  STEP 13: could not list unmapped units: {exc}')

        run("""
            UPDATE inventory_items
            SET base_unit_key = 'pieza'
            WHERE base_unit_key IS NULL
        """, 'backfill unit fallback→pieza')

        # ── STEP 14: FK constraint base_unit_key → unit_catalog ───────────────
        run("""
            DO $$
            BEGIN
              IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname='fk_inventory_items_base_unit'
                  AND conrelid='inventory_items'::regclass
              ) THEN
                ALTER TABLE inventory_items
                  ADD CONSTRAINT fk_inventory_items_base_unit
                  FOREIGN KEY (base_unit_key) REFERENCES unit_catalog(key) ON DELETE RESTRICT;
              END IF;
            END $$;
        """, 'fk base_unit_key')

        # ── STEP 15: NOT NULL on base_unit_key (safe only after backfill) ─────
        run("""
            DO $$
            BEGIN
              IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name='inventory_items' AND column_name='base_unit_key'
                  AND is_nullable='YES'
              ) AND NOT EXISTS (
                SELECT 1 FROM inventory_items WHERE base_unit_key IS NULL
              ) THEN
                ALTER TABLE inventory_items
                  ALTER COLUMN base_unit_key SET NOT NULL;
              END IF;
            END $$;
        """, 'base_unit_key SET NOT NULL')

        # ── STEP 16: Populate insumos_base from menu_item_ingredients ─────────
        # One-time lift of the legacy recipe table into insumos_base.
        #
        # DANGER, and the reason for the guard below. Migration 032 DELETES ten
        # insumos_base rows to kill the Rusa, Combo Dogo and Cubeta double
        # deductions. Those same rows still exist in menu_item_ingredients. This
        # INSERT would put them straight back on the next container start, and
        # the container restarts at every Windows login. The fix would silently
        # undo itself overnight and nobody would see it until the Fresca count
        # drifted again.
        #
        # Migration 029b archives and empties menu_item_ingredients and blocks
        # writes to it, so after 029b this SELECT reads an empty table and is
        # already a no-op. The guard makes that safety explicit rather than
        # incidental: once 029b is registered, STEP 16 never runs again, no
        # matter what ends up back in the legacy table.
        run("""
            DO $$
            BEGIN
              IF to_regclass('public.schema_migrations') IS NOT NULL
                 AND EXISTS (SELECT 1 FROM schema_migrations WHERE version = '029b') THEN
                RAISE NOTICE 'STEP 16 skipped: 029b retired menu_item_ingredients';
                RETURN;
              END IF;

              INSERT INTO insumos_base
                (id, menu_item_id, inventory_item_id, quantity, deduction_unit_key, created_at)
              SELECT
                mii.id,
                mii.menu_item_id,
                mii.inventory_item_id,
                mii.quantity,
                COALESCE(ii.base_unit_key, 'pieza'),
                NOW()
              FROM menu_item_ingredients mii
              JOIN inventory_items ii ON ii.id = mii.inventory_item_id
              WHERE ii.base_unit_key IS NOT NULL
              ON CONFLICT (menu_item_id, inventory_item_id) DO NOTHING;
            END $$;
        """, 'populate insumos_base from menu_item_ingredients')

        # ── STEP 17: Indexes ──────────────────────────────────────────────────
        indexes = [
            ("idx_inventory_items_category",
             "CREATE INDEX IF NOT EXISTS idx_inventory_items_category ON inventory_items (category)"),
            ("idx_inventory_items_is_active",
             "CREATE INDEX IF NOT EXISTS idx_inventory_items_is_active ON inventory_items (is_active)"),
            ("idx_inventory_items_base_unit_key",
             "CREATE INDEX IF NOT EXISTS idx_inventory_items_base_unit_key ON inventory_items (base_unit_key)"),
            ("idx_inventory_items_category_name",
             "CREATE INDEX IF NOT EXISTS idx_inventory_items_category_name ON inventory_items (category, name)"),
            ("idx_inventory_movements_item_created",
             "CREATE INDEX IF NOT EXISTS idx_inventory_movements_item_created "
             "ON inventory_movements (inventory_item_id, created_at DESC)"),
            ("idx_inventory_movements_event_type",
             "CREATE INDEX IF NOT EXISTS idx_inventory_movements_event_type "
             "ON inventory_movements (event_type)"),
            ("idx_inventory_movements_reference_id",
             "CREATE INDEX IF NOT EXISTS idx_inventory_movements_reference_id "
             "ON inventory_movements (reference_id) WHERE reference_id IS NOT NULL"),
            ("idx_inventory_movements_restock",
             "CREATE INDEX IF NOT EXISTS idx_inventory_movements_restock "
             "ON inventory_movements (inventory_item_id, created_at) "
             "WHERE event_type = 'RESTOCK'"),
            ("idx_insumos_base_inventory_item",
             "CREATE INDEX IF NOT EXISTS idx_insumos_base_inventory_item "
             "ON insumos_base (inventory_item_id)"),
            ("idx_sale_item_costs_line_item",
             "CREATE INDEX IF NOT EXISTS idx_sale_item_costs_line_item "
             "ON sale_item_costs (ticket_line_item_id)"),
            ("idx_sale_item_costs_inventory_item",
             "CREATE INDEX IF NOT EXISTS idx_sale_item_costs_inventory_item "
             "ON sale_item_costs (inventory_item_id)"),
            ("idx_sale_item_costs_recorded_at",
             "CREATE INDEX IF NOT EXISTS idx_sale_item_costs_recorded_at "
             "ON sale_item_costs (recorded_at)"),
        ]
        for name, stmt in indexes:
            run(stmt, name)

        # ── STEP 18: TipDistributionConfig seed ───────────────────────────────
        from .models.cash_session import TipDistributionConfig as TDC
        if not TDC.query.get(1):
            db.session.add(TDC(id=1))
            db.session.commit()
            print('  + TipDistributionConfig default row created')

        print('✅ Database tables created / schema updated (inventory v2).')

        # ── STEP 19: Suppliers table index (table itself created by db.create_all) ─
        run(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_suppliers_name "
            "ON suppliers (lower(name)) WHERE is_active = TRUE",
            'uq_suppliers_name'
        )

        # ── STEP 20: Fix duplicate sort_order on menu categories ──────────────
        db.session.execute(db.text(
            "UPDATE menu_categories SET sort_order = 35 "
            "WHERE name = 'Cubetas de Cerveza' AND sort_order = 3"
        ))
        db.session.commit()
        print("STEP 20: menu_categories sort_order conflict fixed")

        # ── STEP 21: Express Sale / Rappi / Pool-cancel columns ───────────────
        for stmt in [
            # Ticket type discriminator (TABLE | EXPRESS | DELIVERY)
            "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS ticket_type VARCHAR(20) NOT NULL DEFAULT 'TABLE'",
            # Rappi order reference (required for DELIVERY tickets)
            "ALTER TABLE tickets ADD COLUMN IF NOT EXISTS rappi_order_id VARCHAR(100)",
            # Widen payment_type to hold 'EXTERNAL' (was VARCHAR(10)).
            # Guarded: once the analytics views exist (STEP 26) they depend on this
            # column, so an unconditional ALTER fails with "cannot alter type of a
            # column used by a view" on EVERY startup -- even though the widening
            # was already applied. A permanently-failing step trains operators to
            # ignore warnings, so skip it when the column is already wide enough.
            """
            DO $$
            BEGIN
              IF COALESCE((SELECT character_maximum_length
                             FROM information_schema.columns
                            WHERE table_schema='public' AND table_name='tickets'
                              AND column_name='payment_type'), 0) < 20 THEN
                ALTER TABLE tickets ALTER COLUMN payment_type TYPE VARCHAR(20);
              END IF;
            END $$;
            """,
            # Pool timer status for explicit cancellation (ACTIVE | CANCELLED | COMPLETED)
            "ALTER TABLE pool_timer_sessions ADD COLUMN IF NOT EXISTS status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE'",
            "ALTER TABLE pool_timer_sessions ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMP WITH TIME ZONE",
            "ALTER TABLE pool_timer_sessions ADD COLUMN IF NOT EXISTS cancelled_by VARCHAR(36)",
            # Backfill existing completed sessions so status is consistent
            "UPDATE pool_timer_sessions SET status = 'COMPLETED' WHERE end_time IS NOT NULL AND status = 'ACTIVE'",
            # Replace the old "open ticket must have resource" constraint so that
            # EXPRESS and DELIVERY tickets (which intentionally have no resource)
            # can be created while still enforcing the rule for TABLE tickets.
            "ALTER TABLE tickets DROP CONSTRAINT IF EXISTS chk_open_ticket_has_resource",
            """ALTER TABLE tickets ADD CONSTRAINT chk_open_ticket_has_resource
               CHECK (
                 (status <> 'OPEN')
                 OR (resource_id IS NOT NULL)
                 OR (ticket_type IN ('EXPRESS', 'DELIVERY', 'STAFF'))
               )""",
        ]:
            run(stmt, 'step21')
        print("STEP 21: express/rappi/void-timer columns added")

        # ── STEP 22: Quantity promotions (BOGO / QTY_PERCENT_DISCOUNT) ────────
        # Configuration columns for the quantity-driven promotion engine.
        # Defaults match the model so pre-existing promotion rows keep their
        # current behaviour (HAPPY_HOUR / ITEM_DISCOUNT ignore these columns).
        for stmt in [
            "ALTER TABLE promotions ADD COLUMN IF NOT EXISTS eligible_item_ids TEXT",
            "ALTER TABLE promotions ADD COLUMN IF NOT EXISTS required_quantity INTEGER DEFAULT 2",
            "ALTER TABLE promotions ADD COLUMN IF NOT EXISTS free_quantity INTEGER DEFAULT 1",
            "ALTER TABLE promotions ADD COLUMN IF NOT EXISTS discounted_quantity INTEGER DEFAULT 1",
            "ALTER TABLE promotions ADD COLUMN IF NOT EXISTS max_applications_per_ticket INTEGER",
            "ALTER TABLE promotions ADD COLUMN IF NOT EXISTS is_stackable BOOLEAN DEFAULT FALSE",
            "ALTER TABLE promotions ADD COLUMN IF NOT EXISTS combine_across_items BOOLEAN DEFAULT FALSE",
            "ALTER TABLE promotions ADD COLUMN IF NOT EXISTS priority INTEGER DEFAULT 0",
            # Quantity promos are recomputed per ticket, so these two lookups
            # run on every item add / void.
            "CREATE INDEX IF NOT EXISTS ix_line_item_promotions_ticket_id ON line_item_promotions (ticket_id)",
            "CREATE INDEX IF NOT EXISTS ix_line_item_promotions_line_item_id ON line_item_promotions (line_item_id)",
            "CREATE INDEX IF NOT EXISTS ix_promotions_active_type ON promotions (is_active, promo_type)",
        ]:
            run(stmt, 'step22')
        print("STEP 22: quantity promotion columns added")

        # ── STEP 23: Promotion confirmation + time-of-day window ──────────────
        # requires_confirmation defaults to FALSE so every existing promotion
        # keeps applying automatically. The time window itself reuses the
        # happy_hour_start / happy_hour_end columns already on the table.
        for stmt in [
            "ALTER TABLE promotions ADD COLUMN IF NOT EXISTS requires_confirmation BOOLEAN DEFAULT FALSE",
            """CREATE TABLE IF NOT EXISTS ticket_promo_decisions (
                   id           VARCHAR(36) PRIMARY KEY,
                   ticket_id    VARCHAR(36) NOT NULL REFERENCES tickets(id),
                   promotion_id VARCHAR(36) NOT NULL REFERENCES promotions(id),
                   decision     VARCHAR(10) NOT NULL,
                   decided_by   VARCHAR(36) REFERENCES users(id),
                   decided_at   TIMESTAMPTZ DEFAULT NOW(),
                   CONSTRAINT uq_ticket_promo_decision UNIQUE (ticket_id, promotion_id)
               )""",
            "CREATE INDEX IF NOT EXISTS ix_ticket_promo_decisions_ticket_id ON ticket_promo_decisions (ticket_id)",
        ]:
            run(stmt, 'step23')
        print("STEP 23: promotion confirmation + time window added")

        # ── STEP 24: modifier_groups.split_modifier_qty ───────────────────────
        # Column exists in the model but was never added via a migration step.
        # Any ORM query on modifier_groups selects this column by name, so the
        # DB must have it or every modifier-group read fails in production.
        run(
            "ALTER TABLE modifier_groups ADD COLUMN IF NOT EXISTS split_modifier_qty BOOLEAN DEFAULT FALSE",
            'step24',
        )
        print("STEP 24: modifier_groups.split_modifier_qty added")

        # ── STEP 25: Fixed operating costs (gastos fijos mensuales) ───────────
        # Until now the platform could only report GROSS profit. These are the
        # monthly costs that exist whether or not a single ticket is sold, so
        # they are what turns gross profit into net profit and makes a
        # break-even point computable. The owner enters them in Configuración →
        # Costos fijos mensuales. A new install starts with NONE (it used to be
        # seeded with Bola 8's own rent and payroll); until one is entered the
        # owner's Inicio and Analítica → Rentabilidad show a reminder.
        run("""
            CREATE TABLE IF NOT EXISTS fixed_costs (
                id          VARCHAR(36) PRIMARY KEY,
                concepto    VARCHAR(120) NOT NULL UNIQUE,
                categoria   VARCHAR(40),
                monto_cents INTEGER NOT NULL DEFAULT 0,
                is_active   BOOLEAN NOT NULL DEFAULT TRUE,
                notas       TEXT,
                updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """, 'step25_table')
        print("STEP 25: fixed_costs table ready")

        # ── STEP 26: Analytics layer — derived v_bola8_* views + indexes ──────
        # Creates the seven new analytics views (payment breakdown, cash flow,
        # cost coverage, inventory variance, staff performance, operational
        # anomalies, promo redemptions). The thirteen ORIGINAL v_bola8_* views
        # are never modified. Skips gracefully if the two foundation views
        # (v_bola8_lineas_venta / v_bola8_tickets_cerrados) are absent — they
        # are not defined in this repo. See docs/analytics-blueprint.md.
        try:
            from .analytics_views import ensure_analytics_views
            ensure_analytics_views(db)
        except Exception as exc:  # noqa: BLE001
            db.session.rollback()
            print(f"STEP 26: analytics layer FAILED — {exc}")
            print("         init-db continues; dashboards will 503 until fixed.")

        # ── STEP 27+ lives in migrations/sql, not here ────────────────────────
        # Everything from 027 onward ships as versioned .sql files applied by
        # `flask apply-migrations` (see app/migrations_runner.py). Do NOT add new
        # STEPs below — a change expressed here and in a .sql file will drift,
        # and init-db's run() helper swallows errors, which is exactly the wrong
        # behaviour for a trigger or an assertion.
        print("STEP 27+: see `flask apply-migrations` (migrations/sql/manifest.txt)")

    register_migration_commands(app)

    @app.cli.command('factory-finalize')
    def factory_finalize():
        """Re-derive credentials from env on a machine built from a factory template.

        WHY THIS EXISTS
            scripts/deploy/factory_template.sql ships the real menu but no
            secrets: every account is left with a sentinel password_hash that
            cannot match any bcrypt verification. It cannot ship real hashes,
            because a template is copied to machines this bar does not control.

            It also cannot simply delete the accounts and let seed.py rebuild
            them, because seed.py returns early only when a user already exists
            -- with none, it would proceed to lay its demo wings menu on top of
            the real one.

            So the accounts ship credential-less and this command fills them in
            from the environment, using the same env vars and the same hashing
            seed.py uses. Runs on every boot; does nothing unless the template
            marker is present, so it is safe in the entrypoint.
        """
        import os
        from sqlalchemy import text
        from .models.user import User

        SENTINEL = 'FACTORY_TEMPLATE_AWAITING_RESET'
        FLAG = 'factory_template.pending_credential_reset'

        pending = None
        try:
            pending = db.session.execute(
                text('SELECT value FROM settings WHERE key = :k'), {'k': FLAG}
            ).scalar()
        except Exception as exc:
            # This runs on every boot, including the bar's existing POS, under
            # `set -e`. A missing settings table on some older database must not
            # be the reason the POS fails to start.
            db.session.rollback()
            print(f"factory-finalize: skipped ({exc.__class__.__name__})")
            return

        if pending != 'true':
            return

        # username -> (password env var, default, pin env var, default)
        creds = {
            'admin':    ('ADMIN_PASSWORD',    'admin123',   'ADMIN_PIN',   '1234'),
            'manager':  ('MANAGER_PASSWORD',  'manager123', 'MANAGER_PIN', '5678'),
            'waiter1':  ('WAITER1_PASSWORD',  'waiter123',  None,          None),
            'waiter2':  ('WAITER2_PASSWORD',  'waiter123',  None,          None),
            'kitchen':  ('KITCHEN_PASSWORD',  'kitchen123', None,          None),
            'barstaff': ('BARSTAFF_PASSWORD', 'bar123',     None,          None),
        }

        done = []
        for username, (pw_var, pw_def, pin_var, pin_def) in creds.items():
            user = User.query.filter_by(username=username).first()
            if user is None:
                continue
            user.set_password(os.environ.get(pw_var, pw_def))
            if pin_var:
                user.set_pin(os.environ.get(pin_var, pin_def))
            done.append(username)

        # Refuse to clear the marker while anyone is still unusable. Leaving the
        # flag set means the next boot retries; clearing it would strand the
        # account permanently with a password nobody can enter.
        stranded = User.query.filter_by(password_hash=SENTINEL).all()
        stranded = [u.username for u in stranded if u.username not in done]
        if stranded:
            db.session.rollback()
            print(f"factory-finalize: FAILED -- no credentials defined for {', '.join(stranded)}")
            print("                  those accounts cannot be logged into; "
                  "delete them or add their env vars, then restart.")
            return

        db.session.execute(text('DELETE FROM settings WHERE key = :k'), {'k': FLAG})
        db.session.commit()
        print(f"factory-finalize: credentials set from environment for {len(done)} account(s): "
              f"{', '.join(sorted(done))}")

    # ── CLI: license (the updater parses this output) ────────────────────────
    @app.cli.command('license-info')
    @click.option('--install-id', 'only_install_id', is_flag=True,
                  help='Print only this install id.')
    def license_info(only_install_id):
        """Print this install's license status as JSON (or only its install id)."""
        import json
        from .services import license_svc
        if only_install_id:
            click.echo(license_svc.install_id())
            return
        click.echo(json.dumps(license_svc.status(), sort_keys=True))

    @app.cli.command('license-apply')
    @click.argument('code')
    def license_apply(code):
        """Apply a license code. Exit 0 + status JSON, or exit 1 with the error code as the last line."""
        import json
        from .services import license_svc
        try:
            result = license_svc.apply(code)
        except license_svc.LicenseError as exc:
            click.echo(f'license-apply: refused ({exc})', err=True)
            click.echo(exc.code)
            raise SystemExit(1)
        except Exception as exc:                         # noqa: BLE001
            click.echo(f'license-apply: failed ({exc.__class__.__name__}: {exc})', err=True)
            click.echo('LICENSE_ERROR')
            raise SystemExit(1)
        click.echo(json.dumps(result, sort_keys=True))

    @app.cli.command('restate-costs')
    @click.option('--dry-run', is_flag=True, help='Report what would change without writing.')
    def restate_costs(dry_run):
        """Recompute historical sale_item_costs from current inventory unit costs.

        WHY THIS EXISTS
            sale_item_costs.total_cost_cents is a snapshot written at sale time.
            64 of 76 active inventory items had unit_cost_cents = 0, so the
            deduction engine correctly resolved the recipe and then multiplied by
            zero — 3,582 of 5,870 sold lines carry a cost of 0, and reported gross
            margin sits at an impossible 97.2%.

            Once real unit costs are entered, this command restates the existing
            rows so 90 days of history become analysable immediately instead of
            starting the clock over.

        IMPORTANT
            This applies TODAY'S unit cost to PAST sales. It is a current-cost
            restatement, not true historical cost. Acceptable over a 90-day window
            with stable supplier pricing — but every profit surface must keep
            showing cobertura_costo_pct so the caveat stays visible.

            Rows that already have a non-zero cost are left ALONE: they were
            captured against the real cost at the time and are more accurate than
            anything we would overwrite them with.
        """
        from .services import cost_svc

        preview = cost_svc.restate_preview()
        print(f"Rows to restate      : {preview['filas']}")
        print(f"Sale lines affected  : {preview['lineas']}")
        print(f"Cost to be recorded  : ${preview['nuevo_costo_cents'] / 100:,.2f} MXN")
        print(f"Items still unpriced : {preview['insumos_sin_costo']} "
              f"(their lines stay at zero cost until a cost is entered)")

        if dry_run:
            print("\n--dry-run: nothing written.")
            return
        if not preview['filas']:
            print("\nNothing to restate. Enter unit costs first "
                  "(Analytics -> Costos lists them by revenue exposure).")
            return

        n = cost_svc.restate()
        db.session.commit()
        print(f"\nRestated {n} rows (stamped cost_restated_at). "
              f"Their margins are current-cost estimates and are labelled as such.")


    @app.cli.command('daily-report')
    @click.option('--date', default=None, help='Target date YYYY-MM-DD (default: yesterday)')
    def send_daily_report(date):
        """Generate and email the daily sales report."""
        from app.services.email_report_svc import generate_and_send_report
        from datetime import date as date_type
        target = None
        if date:
            try:
                target = date_type.fromisoformat(date)
            except ValueError:
                raise click.BadParameter(f"Invalid date '{date}', use YYYY-MM-DD")
        try:
            generate_and_send_report(target_date=target)
            print("Daily report sent successfully.")
        except Exception as exc:
            print(f"ERROR: {exc}")
            raise SystemExit(1)

    @app.cli.command('purchase-forecast')
    @click.option('--send', is_flag=True, help='Email it now (same as the Sunday job)')
    def purchase_forecast(send):
        """Print next week's purchase forecast; --send emails it."""
        from app.services import purchase_svc
        f = purchase_svc.forecast()
        print(purchase_svc.format_text(f, limit=100_000))
        if send:
            try:
                purchase_svc.send_weekly_email()
                print("Purchase forecast emailed.")
            except Exception as exc:
                print(f"ERROR: {exc}")
                raise SystemExit(1)

    @app.cli.command('seed-beer')
    def seed_beer():
        """Idempotently add beer brands, cocktail ingredients, and recipes."""
        from .models.inventory import InventoryItem, MenuItemIngredient, ModifierInventoryRule
        from .models.menu import MenuItem, MenuCategory, ModifierGroup, Modifier, MenuItemModifierGroup
        import uuid as _uuid

        def get_or_create_inv(name, unit, qty, category, threshold=6, shots=None):
            item = InventoryItem.query.filter_by(name=name).first()
            if not item:
                # Map legacy unit to catalog key
                unit_map = {
                    'bottle': 'botella', 'shot': 'caballito', 'can': 'lata',
                    'serving': 'porcion', 'ml': 'ml', 'unit': 'pieza',
                }
                base_unit = unit_map.get(unit, 'pieza')
                item = InventoryItem(
                    # 'unit' is NOT NULL and was omitted here, so this command has
                    # been failing since base_unit_key was introduced. Both are set:
                    # unit is the legacy free-text label, base_unit_key the FK.
                    name=name, unit=unit, base_unit_key=base_unit,
                    stock_quantity=qty, low_stock_threshold=threshold,
                    category=category, shots_per_bottle=shots,
                )
                db.session.add(item)
                db.session.flush()
                print(f'  + Inventory: {name}')
            return item

        def get_or_create_menu_item(name, category_name, price_cents):
            item = MenuItem.query.filter_by(name=name).first()
            if item:
                return item, False
            cat = MenuCategory.query.filter_by(name=category_name).first()
            if not cat:
                print(f'  ⚠ Category not found: {category_name}')
                return None, False
            item = MenuItem(category_id=cat.id, name=name,
                            price_cents=price_cents, is_active=True, sort_order=50)
            db.session.add(item)
            db.session.flush()
            print(f'  + Menu item: {name}')
            return item, True

        def link_ingredient(menu_item_id, inv_item, quantity=1):
            """Attach an ingredient to a menu item. InsumoBase only.

            The legacy MenuItemIngredient write was removed when migration 029b
            emptied and write-blocked that table -- keeping it would make this
            helper raise and abort the whole seed transaction.
            """
            from .models.inventory import InsumoBase
            if not InsumoBase.query.filter_by(
                menu_item_id=menu_item_id, inventory_item_id=inv_item.id
            ).first():
                db.session.add(InsumoBase(
                    menu_item_id=menu_item_id,
                    inventory_item_id=inv_item.id,
                    quantity=quantity,
                    deduction_unit_key=inv_item.base_unit_key,
                ))

        print('🍺 Seeding beer & cocktail inventory...')

        beer_brands = [
            ('Corona Bottle', 48), ('XX Lager Bottle', 48), ('Pacifico Bottle', 48),
            ('Sol Bottle', 48), ('Tecate Bottle', 48), ('Modelo Negra Bottle', 24),
            ('Victoria Bottle', 24),
        ]
        beer_inv = {}
        for name, qty in beer_brands:
            beer_inv[name] = get_or_create_inv(name, 'bottle', qty, 'beer', threshold=12)

        tb_shot   = get_or_create_inv('Tequila Blanco Shot',    'shot', 30, 'spirit', threshold=5)
        tb_bottle = get_or_create_inv('Tequila Blanco Bottle',  'bottle', 6, 'spirit', threshold=2, shots=15)
        if tb_bottle.yields_item_id is None:
            tb_bottle.yields_item_id = tb_shot.id

        tr_shot   = get_or_create_inv('Tequila Reposado Shot',   'shot', 30, 'spirit', threshold=5)
        tr_bottle = get_or_create_inv('Tequila Reposado Bottle', 'bottle', 4, 'spirit', threshold=2, shots=15)
        if tr_bottle.yields_item_id is None:
            tr_bottle.yields_item_id = tr_shot.id

        clamato    = get_or_create_inv('Clamato',    'ml',  5000, 'mixer', threshold=500)
        triple_sec = get_or_create_inv('Triple Sec', 'ml',   700, 'mixer', threshold=100)
        lime_juice = get_or_create_inv('Lime Juice', 'ml',   500, 'mixer', threshold=100)
        soda_can   = get_or_create_inv('Soda Can',   'can',  120, 'mixer', threshold=12)

        db.session.flush()

        beer_prices = {
            'Corona': 8000, 'XX Lager': 8000, 'Pacifico': 8000,
            'Sol': 7500,    'Tecate': 7500,    'Modelo Negra': 9000, 'Victoria': 7500,
        }
        for brand, price in beer_prices.items():
            menu_item, created = get_or_create_menu_item(brand, 'Beer & Drafts', price)
            if menu_item and created:
                inv_item = beer_inv.get(f'{brand} Bottle')
                if inv_item:
                    link_ingredient(menu_item.id, inv_item, quantity=1)

        michelada, _ = get_or_create_menu_item('Michelada', 'Beer & Drafts', 11000)
        if michelada:
            link_ingredient(michelada.id, clamato, quantity=90)

            mg = ModifierGroup.query.filter_by(name='Beer Brand').first()
            if not mg:
                mg = ModifierGroup(name='Beer Brand', is_mandatory=True,
                                   min_selections=1, max_selections=1)
                db.session.add(mg)
                db.session.flush()
                for brand in ['Corona', 'XX Lager', 'Pacifico', 'Sol',
                              'Tecate', 'Modelo Negra', 'Victoria']:
                    mod = Modifier(modifier_group_id=mg.id, name=brand, price_cents=0)
                    db.session.add(mod)
                    db.session.flush()
                    inv_item = beer_inv.get(f'{brand} Bottle')
                    if inv_item:
                        db.session.add(ModifierInventoryRule(
                            modifier_id=mod.id, inventory_item_id=inv_item.id, quantity=1))
                print('  + Modifier group: Beer Brand')

            existing_link = MenuItemModifierGroup.query.filter_by(
                menu_item_id=michelada.id, modifier_group_id=mg.id).first()
            if not existing_link:
                db.session.add(MenuItemModifierGroup(
                    menu_item_id=michelada.id, modifier_group_id=mg.id))

        margarita = MenuItem.query.filter_by(name='Margarita').first()
        if margarita:
            # Probe InsumoBase, not the retired MenuItemIngredient: after 029b that
            # table is always empty, so the old guard was always true and this block
            # re-ran on every invocation.
            from .models.inventory import InsumoBase as _IB
            if not _IB.query.filter_by(menu_item_id=margarita.id).first():
                link_ingredient(margarita.id, tb_shot,    quantity=1)
                link_ingredient(margarita.id, triple_sec, quantity=30)
                print('  + Margarita recipe: 1 tequila shot + 30ml triple sec')

        bs_blanco, bs_b_created = get_or_create_menu_item(
            'Bottle Service - Tequila Blanco', 'Cocktails', 80000)
        if bs_blanco and bs_b_created:
            link_ingredient(bs_blanco.id, tb_bottle, quantity=1)
            link_ingredient(bs_blanco.id, soda_can,  quantity=3)

        bs_repo, bs_r_created = get_or_create_menu_item(
            'Bottle Service - Tequila Reposado', 'Cocktails', 95000)
        if bs_repo and bs_r_created:
            link_ingredient(bs_repo.id, tr_bottle, quantity=1)
            link_ingredient(bs_repo.id, soda_can,  quantity=3)

        db.session.commit()
        print('✅ Beer & cocktail inventory seeded.')

    # ── CLI: seed-buckets ─────────────────────────────────────────────────────
    @app.cli.command('seed-buckets')
    def seed_buckets():
        """Idempotently add Beer Bucket menu items with per-brand beer selection."""
        from .models.inventory import InventoryItem, ModifierInventoryRule
        from .models.menu import MenuItem, MenuCategory, ModifierGroup, Modifier, MenuItemModifierGroup

        def get_inv(name):
            return InventoryItem.query.filter_by(name=name).first()

        def get_or_create_category(name, routing, sort_order):
            cat = MenuCategory.query.filter_by(name=name).first()
            if not cat:
                cat = MenuCategory(name=name, routing=routing, sort_order=sort_order)
                db.session.add(cat)
                db.session.flush()
                print(f'  + Category: {name}')
            return cat

        def build_bucket_group(group_name, brand_names, beer_count):
            mg = ModifierGroup.query.filter_by(name=group_name).first()
            if not mg:
                mg = ModifierGroup(name=group_name, is_mandatory=True,
                                   min_selections=beer_count, max_selections=beer_count,
                                   allow_multiple=True)
                db.session.add(mg)
                db.session.flush()
                for brand in brand_names:
                    inv = get_inv(f'{brand} Bottle')
                    if not inv:
                        print(f'  ⚠ Inventory not found: {brand} Bottle — run seed-beer first')
                        continue
                    mod = Modifier(modifier_group_id=mg.id, name=brand, price_cents=0)
                    db.session.add(mod)
                    db.session.flush()
                    db.session.add(ModifierInventoryRule(
                        modifier_id=mod.id, inventory_item_id=inv.id, quantity=1))
                print(f'  + Modifier group: {group_name}')
            return mg

        print('🪣 Seeding beer buckets...')
        cat_buckets = get_or_create_category('Beer Buckets', 'BAR', sort_order=3)
        all_brands     = ['Corona', 'XX Lager', 'Pacifico', 'Sol',
                          'Tecate', 'Modelo Negra', 'Victoria']
        premium_brands = ['Corona', 'Modelo Negra', 'Victoria', 'Pacifico']

        simple_group  = build_bucket_group('Bucket Beers - Simple',  all_brands,     beer_count=10)
        premium_group = build_bucket_group('Bucket Beers - Premium', premium_brands, beer_count=10)

        simple = MenuItem.query.filter_by(name='Simple Beer Bucket (10 beers)').first()
        if not simple:
            simple = MenuItem(category_id=cat_buckets.id,
                              name='Simple Beer Bucket (10 beers)',
                              price_cents=70000, is_active=True, sort_order=1)
            db.session.add(simple)
            db.session.flush()
            db.session.add(MenuItemModifierGroup(
                menu_item_id=simple.id, modifier_group_id=simple_group.id))
            print('  + Menu item: Simple Beer Bucket (10 beers)')

        premium = MenuItem.query.filter_by(name='Premium Beer Bucket (10 beers)').first()
        if not premium:
            premium = MenuItem(category_id=cat_buckets.id,
                               name='Premium Beer Bucket (10 beers)',
                               price_cents=95000, is_active=True, sort_order=2)
            db.session.add(premium)
            db.session.flush()
            db.session.add(MenuItemModifierGroup(
                menu_item_id=premium.id, modifier_group_id=premium_group.id))
            print('  + Menu item: Premium Beer Bucket (10 beers)')

        db.session.commit()
        print('✅ Beer buckets seeded.')

    # ── Health check ──────────────────────────────────────────────────────────
    @app.route('/api/v1/health')
    def health():
        from app.version import SERVER_VERSION
        from app.models.setting import Setting
        out = {'status': 'ok', 'server_version': SERVER_VERSION, 'min_mobile_version': '1.0.0',
               'features': ['socket_handshake_auth', 'idempotent_add_item', 'idempotent_close']}
        try:
            row = Setting.query.get('min_mobile_version')
            if row and row.value:
                out['min_mobile_version'] = row.value
        except Exception:  # noqa: BLE001 - health must never 500
            from app.extensions import db
            db.session.rollback()
            out['db'] = 'error'
        return out

    return app
