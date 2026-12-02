import uuid
from app.extensions import db

# One CHECK for the whole reward shape: each kind carries exactly the fields it
# needs and no others. Kept in one place so the model and migration 060 agree.
LINK_SHAPE_CHECK = (
    "kind IN ('PRODUCT','POOL','BILL') AND ("
    "(kind = 'PRODUCT' AND ((pct IS NOT NULL) <> (amount_cents IS NOT NULL))"
    " AND (item_ids IS NOT NULL OR category_id IS NOT NULL)"
    " AND free_minutes IS NULL AND cap_cents IS NULL)"
    " OR (kind = 'POOL' AND free_minutes BETWEEN 1 AND 600"
    " AND pct IS NULL AND amount_cents IS NULL AND cap_cents IS NULL"
    " AND item_ids IS NULL AND category_id IS NULL)"
    " OR (kind = 'BILL' AND ((pct IS NOT NULL) <> (amount_cents IS NOT NULL))"
    " AND (cap_cents IS NULL OR cap_cents >= 0)"
    " AND free_minutes IS NULL AND item_ids IS NULL AND category_id IS NULL)"
    ") AND (pct IS NULL OR pct BETWEEN 1 AND 100)"
    " AND (amount_cents IS NULL OR amount_cents > 0)"
)

ACTIVE_STATUSES_SQL = "('LINKED','UNCONFIRMED','CONSUMED','REVIEW')"


class LoyaltyRewardLink(db.Model):
    """Maps a frequenteasy reward to what it discounts in this POS."""
    __tablename__ = 'loyalty_reward_links'

    reward_id    = db.Column(db.String(64), primary_key=True)
    title        = db.Column(db.String(200), nullable=False)
    kind         = db.Column(db.String(12), nullable=False)
    pct          = db.Column(db.Integer)
    amount_cents = db.Column(db.Integer)
    cap_cents    = db.Column(db.Integer)
    free_minutes = db.Column(db.Integer)
    item_ids     = db.Column(db.Text)            # JSON list of menu item ids
    category_id  = db.Column(db.String(36), db.ForeignKey('menu_categories.id'))
    updated_at   = db.Column(db.DateTime(timezone=True), server_default=db.func.now(),
                             onupdate=db.func.now())

    __table_args__ = (
        db.CheckConstraint(LINK_SHAPE_CHECK, name='loyalty_reward_links_shape_check'),
    )


class TicketLoyaltyRedemption(db.Model):
    __tablename__ = 'ticket_loyalty_redemptions'

    id            = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    ticket_id     = db.Column(db.String(36), db.ForeignKey('tickets.id'), nullable=False, index=True)
    canje_id      = db.Column(db.String(64))     # NULL while offline-unconfirmed
    pin           = db.Column(db.String(6), nullable=False)
    customer_name = db.Column(db.String(200))
    reward_id     = db.Column(db.String(64))
    reward_title  = db.Column(db.String(200))
    # Snapshot of the link at apply time.
    kind          = db.Column(db.String(12), nullable=False)
    pct           = db.Column(db.Integer)
    amount_cents  = db.Column(db.Integer)
    cap_cents     = db.Column(db.Integer)
    free_minutes  = db.Column(db.Integer)
    item_ids      = db.Column(db.Text)
    category_id   = db.Column(db.String(36))
    target_line_item_id = db.Column(db.String(36), db.ForeignKey('ticket_line_items.id'))
    discount_cents   = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    pool_saved_cents = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    status        = db.Column(db.String(12), nullable=False)
    review_reason = db.Column(db.Text)
    created_by    = db.Column(db.String(36), db.ForeignKey('users.id'), nullable=False)
    created_at    = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    closed_at     = db.Column(db.DateTime(timezone=True))

    __table_args__ = (
        db.CheckConstraint("kind IN ('PRODUCT','POOL','BILL')",
                           name='ticket_loyalty_redemptions_kind_check'),
        db.CheckConstraint("status IN ('LINKED','UNCONFIRMED','CONSUMED','RELEASED','REVIEW')",
                           name='ticket_loyalty_redemptions_status_check'),
        db.Index('uq_ticket_loyalty_redemptions_active_canje', 'canje_id', unique=True,
                 postgresql_where=db.text(
                     f"status IN {ACTIVE_STATUSES_SQL} AND canje_id IS NOT NULL")),
    )


class LoyaltyOutbox(db.Model):
    """Calls to frequenteasy that still have to be sent (consume/release/confirm)."""
    __tablename__ = 'loyalty_outbox'

    id              = db.Column(db.BigInteger, primary_key=True, autoincrement=True)
    redemption_id   = db.Column(db.String(36), db.ForeignKey('ticket_loyalty_redemptions.id'),
                                nullable=False, index=True)
    action          = db.Column(db.String(10), nullable=False)
    attempts        = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    next_attempt_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    last_error      = db.Column(db.Text)
    done_at         = db.Column(db.DateTime(timezone=True))
    created_at      = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    __table_args__ = (
        db.CheckConstraint("action IN ('consume','release','confirm')",
                           name='loyalty_outbox_action_check'),
    )
