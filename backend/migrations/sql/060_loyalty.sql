-- ============================================================================
-- 060_loyalty.sql
-- frequenteasy loyalty rewards at the POS.
--
--   loyalty_reward_links           what each frequenteasy reward discounts here
--                                  (PRODUCT, POOL or BILL), one row per reward.
--   ticket_loyalty_redemptions     a reward applied to a ticket, with a snapshot
--                                  of the link and the discount it gave.
--                                  canje_id is unique while the redemption is
--                                  active (not RELEASED).
--   loyalty_outbox                 calls to frequenteasy still to be sent
--                                  (consume, release, confirm), retried later.
-- Off by default: the feature is gated by the setting loyalty.enabled.
-- On a fresh install init-db runs db.create_all() BEFORE migrations, so the
-- tables may already exist from the models. Everything below is idempotent.
-- Depends on: 059
-- ============================================================================

BEGIN;

DO $$ BEGIN
    IF NOT _applied('059') THEN RAISE EXCEPTION '059 must be applied before 060.'; END IF;
END $$;

CREATE TABLE IF NOT EXISTS loyalty_reward_links (
    reward_id    varchar(64)  PRIMARY KEY,
    title        varchar(200) NOT NULL,
    kind         varchar(12)  NOT NULL,
    pct          integer,
    amount_cents integer,
    cap_cents    integer,
    free_minutes integer,
    item_ids     text,
    category_id  varchar(36)  REFERENCES menu_categories(id),
    updated_at   timestamptz  DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ticket_loyalty_redemptions (
    id                  varchar(36)  PRIMARY KEY,
    ticket_id           varchar(36)  NOT NULL REFERENCES tickets(id),
    canje_id            varchar(64),
    pin                 varchar(6)   NOT NULL,
    customer_name       varchar(200),
    reward_id           varchar(64),
    reward_title        varchar(200),
    kind                varchar(12)  NOT NULL,
    pct                 integer,
    amount_cents        integer,
    cap_cents           integer,
    free_minutes        integer,
    item_ids            text,
    category_id         varchar(36),
    target_line_item_id varchar(36)  REFERENCES ticket_line_items(id),
    discount_cents      integer      NOT NULL DEFAULT 0,
    pool_saved_cents    integer      NOT NULL DEFAULT 0,
    status              varchar(12)  NOT NULL,
    review_reason       text,
    created_by          varchar(36)  NOT NULL REFERENCES users(id),
    created_at          timestamptz  DEFAULT now(),
    closed_at           timestamptz
);

CREATE TABLE IF NOT EXISTS loyalty_outbox (
    id              bigserial    PRIMARY KEY,
    redemption_id   varchar(36)  NOT NULL REFERENCES ticket_loyalty_redemptions(id),
    action          varchar(10)  NOT NULL,
    attempts        integer      NOT NULL DEFAULT 0,
    next_attempt_at timestamptz  DEFAULT now(),
    last_error      text,
    done_at         timestamptz,
    created_at      timestamptz  DEFAULT now()
);

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'loyalty_reward_links_shape_check' AND conrelid = 'loyalty_reward_links'::regclass) THEN
        ALTER TABLE loyalty_reward_links ADD CONSTRAINT loyalty_reward_links_shape_check
            CHECK (kind IN ('PRODUCT','POOL','BILL') AND ((kind = 'PRODUCT' AND ((pct IS NOT NULL) <> (amount_cents IS NOT NULL)) AND (item_ids IS NOT NULL OR category_id IS NOT NULL) AND free_minutes IS NULL AND cap_cents IS NULL) OR (kind = 'POOL' AND free_minutes BETWEEN 1 AND 600 AND pct IS NULL AND amount_cents IS NULL AND cap_cents IS NULL AND item_ids IS NULL AND category_id IS NULL) OR (kind = 'BILL' AND ((pct IS NOT NULL) <> (amount_cents IS NOT NULL)) AND (cap_cents IS NULL OR cap_cents >= 0) AND free_minutes IS NULL AND item_ids IS NULL AND category_id IS NULL)) AND (pct IS NULL OR pct BETWEEN 1 AND 100) AND (amount_cents IS NULL OR amount_cents > 0));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ticket_loyalty_redemptions_kind_check' AND conrelid = 'ticket_loyalty_redemptions'::regclass) THEN
        ALTER TABLE ticket_loyalty_redemptions ADD CONSTRAINT ticket_loyalty_redemptions_kind_check
            CHECK (kind IN ('PRODUCT','POOL','BILL'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ticket_loyalty_redemptions_status_check' AND conrelid = 'ticket_loyalty_redemptions'::regclass) THEN
        ALTER TABLE ticket_loyalty_redemptions ADD CONSTRAINT ticket_loyalty_redemptions_status_check
            CHECK (status IN ('LINKED','UNCONFIRMED','CONSUMED','RELEASED','REVIEW'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'loyalty_outbox_action_check' AND conrelid = 'loyalty_outbox'::regclass) THEN
        ALTER TABLE loyalty_outbox ADD CONSTRAINT loyalty_outbox_action_check
            CHECK (action IN ('consume','release','confirm'));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS ix_ticket_loyalty_redemptions_ticket_id
    ON ticket_loyalty_redemptions (ticket_id);
CREATE INDEX IF NOT EXISTS ix_loyalty_outbox_redemption_id
    ON loyalty_outbox (redemption_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ticket_loyalty_redemptions_active_canje
    ON ticket_loyalty_redemptions (canje_id)
    WHERE status IN ('LINKED','UNCONFIRMED','CONSUMED','REVIEW') AND canje_id IS NOT NULL;

INSERT INTO schema_migrations (version, name, notes)
VALUES ('060', 'loyalty', 'frequenteasy loyalty: loyalty_reward_links, ticket_loyalty_redemptions, loyalty_outbox.')
ON CONFLICT (version) DO NOTHING;

DO $done$ BEGIN RAISE NOTICE '060_loyalty: OK'; END $done$;

COMMIT;
