import uuid
from datetime import datetime, timezone
from app.extensions import db


class TipDistributionConfig(db.Model):
    """Single-row config for tip distribution percentages per role group."""
    __tablename__ = 'tip_distribution_config'

    id = db.Column(db.Integer, primary_key=True, default=1)
    floor_pct = db.Column(db.Integer, default=30)    # Waiters / Floor staff
    bar_pct = db.Column(db.Integer, default=40)      # Bar + Manager
    kitchen_pct = db.Column(db.Integer, default=30)  # Kitchen staff
    updated_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        return {
            'floor_pct': self.floor_pct,
            'bar_pct': self.bar_pct,
            'kitchen_pct': self.kitchen_pct,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }


class CashSession(db.Model):
    __tablename__ = 'cash_sessions'

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(10), default='OPEN')   # OPEN, CLOSED
    opening_fund_cents = db.Column(db.Integer, default=0)
    closing_cash_counted_cents = db.Column(db.Integer)
    opened_by = db.Column(db.String(36), db.ForeignKey('users.id'), nullable=False)
    closed_by = db.Column(db.String(36), db.ForeignKey('users.id'))
    opened_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    closed_at = db.Column(db.DateTime(timezone=True))
    notes = db.Column(db.Text)
    # Tips at the close (062). NULL = closed before this feature, or not
    # closed yet. due = that night's tips + pending_in; paid = what left the
    # drawer as tips; pending_after = due - paid (the debt after the close).
    tips_due_cents = db.Column(db.Integer)
    tips_paid_cents = db.Column(db.Integer)
    tips_pending_in_cents = db.Column(db.Integer)
    tips_pending_after_cents = db.Column(db.Integer)

    opener = db.relationship('User', foreign_keys=[opened_by])
    closer = db.relationship('User', foreign_keys=[closed_by])
    expenses = db.relationship('Expense', backref='session', lazy='dynamic', cascade='all,delete-orphan')
    entries = db.relationship('CashEntry', backref='session', lazy='dynamic', cascade='all,delete-orphan')

    def to_dict(self):
        return {
            'id': self.id,
            'date': self.date.isoformat() if self.date else None,
            'status': self.status,
            'opening_fund_cents': self.opening_fund_cents,
            'closing_cash_counted_cents': self.closing_cash_counted_cents,
            'opened_by': self.opened_by,
            'closed_by': self.closed_by,
            'opened_at': self.opened_at.isoformat() if self.opened_at else None,
            'closed_at': self.closed_at.isoformat() if self.closed_at else None,
            'notes': self.notes,
            'tips_due_cents': self.tips_due_cents,
            'tips_paid_cents': self.tips_paid_cents,
            'tips_pending_in_cents': self.tips_pending_in_cents,
            'tips_pending_after_cents': self.tips_pending_after_cents,
        }


class TipDebtMove(db.Model):
    """One change of the pending-tips balance (062), per area. Signed: + owed
    to staff, - paid to staff. The balance of an area is the sum of its moves.
    OWED_AT_CLOSE and PAID_AT_CLOSE belong to a close (session_id);
    PAID_BY_OWNER is the owner paying from outside the drawer (no session);
    PAID_FROM_DRAWER is the owner paying with cash taken from the open
    register (session_id = that register; its expected cash subtracts it)."""
    __tablename__ = 'tip_debt_moves'
    __table_args__ = (
        db.CheckConstraint("kind IN ('OWED_AT_CLOSE','PAID_AT_CLOSE','PAID_BY_OWNER','PAID_FROM_DRAWER')",
                           name='ck_tip_debt_moves_kind'),
        db.CheckConstraint('amount_cents = floor_cents + bar_cents + kitchen_cents',
                           name='ck_tip_debt_moves_sum'),
        db.Index('ix_tip_debt_moves_session_id', 'session_id'),
    )

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    kind = db.Column(db.String(20), nullable=False)
    session_id = db.Column(db.String(36), db.ForeignKey('cash_sessions.id'))
    floor_cents = db.Column(db.Integer, nullable=False)
    bar_cents = db.Column(db.Integer, nullable=False)
    kitchen_cents = db.Column(db.Integer, nullable=False)
    amount_cents = db.Column(db.Integer, nullable=False)
    note = db.Column(db.Text)
    created_by = db.Column(db.String(36), db.ForeignKey('users.id'), nullable=False)
    authorized_by = db.Column(db.String(36), db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=db.func.now())

    def to_dict(self):
        return {
            'id': self.id,
            'kind': self.kind,
            'session_id': self.session_id,
            'floor_cents': self.floor_cents,
            'bar_cents': self.bar_cents,
            'kitchen_cents': self.kitchen_cents,
            'amount_cents': self.amount_cents,
            'note': self.note,
            'created_by': self.created_by,
            'authorized_by': self.authorized_by,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class Expense(db.Model):
    __tablename__ = 'expenses'

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = db.Column(db.String(36), db.ForeignKey('cash_sessions.id'), nullable=False)
    amount_cents = db.Column(db.Integer, nullable=False)
    payment_method = db.Column(db.String(10), nullable=False)  # CASH, CARD
    payee = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    created_by = db.Column(db.String(36), db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    creator = db.relationship('User', foreign_keys=[created_by])

    def to_dict(self):
        return {
            'id': self.id,
            'session_id': self.session_id,
            'amount_cents': self.amount_cents,
            'payment_method': self.payment_method,
            'payee': self.payee,
            'description': self.description,
            'created_by': self.created_by,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class CashEntry(db.Model):
    """Cash put INTO the open drawer (refilling the fund, covering tips). It
    counts in the expected cash. created_by is who typed it, authorized_by is
    the manager or owner whose PIN approved it."""
    __tablename__ = 'cash_entries'
    __table_args__ = (
        db.CheckConstraint('amount_cents > 0', name='ck_cash_entries_amount_positive'),
        db.CheckConstraint("source IN ('SAFE','OWNER','OTHER')", name='ck_cash_entries_source'),
        db.CheckConstraint('length(btrim(note)) > 0', name='ck_cash_entries_note_not_blank'),
        db.Index('ix_cash_entries_session_id', 'session_id'),
    )

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = db.Column(db.String(36), db.ForeignKey('cash_sessions.id'), nullable=False)
    amount_cents = db.Column(db.Integer, nullable=False)
    source = db.Column(db.String(10), nullable=False)   # SAFE, OWNER, OTHER
    note = db.Column(db.Text, nullable=False)
    created_by = db.Column(db.String(36), db.ForeignKey('users.id'), nullable=False)
    authorized_by = db.Column(db.String(36), db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=db.func.now())

    def to_dict(self):
        return {
            'id': self.id,
            'session_id': self.session_id,
            'amount_cents': self.amount_cents,
            'source': self.source,
            'note': self.note,
            'created_by': self.created_by,
            'authorized_by': self.authorized_by,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class CashCount(db.Model):
    """One counted amount of the drawer, by denomination. Append-only: a
    correction is a new row whose supersedes_id points at the one it replaces."""
    __tablename__ = 'cash_counts'
    __table_args__ = (
        db.CheckConstraint("kind IN ('OPENING','CLOSE','DRAWER_LEFT')", name='cash_counts_kind_check'),
        db.Index('ix_cash_counts_session_kind_counted', 'session_id', 'kind', 'counted_at'),
    )

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = db.Column(db.String(36), db.ForeignKey('cash_sessions.id'), nullable=False)
    kind = db.Column(db.String(12), nullable=False)   # OPENING, CLOSE, DRAWER_LEFT
    total_cents = db.Column(db.Integer, nullable=False)
    counted_by = db.Column(db.String(36), db.ForeignKey('users.id'), nullable=False)
    counted_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    note = db.Column(db.Text)
    supersedes_id = db.Column(db.String(36), db.ForeignKey('cash_counts.id'))
    reason = db.Column(db.Text)

    lines = db.relationship('CashCountLine', backref='count', lazy='select')


class CashCountLine(db.Model):
    __tablename__ = 'cash_count_lines'
    __table_args__ = (
        db.CheckConstraint('quantity >= 0', name='cash_count_lines_quantity_check'),
    )

    count_id = db.Column(db.String(36), db.ForeignKey('cash_counts.id', ondelete='RESTRICT'), primary_key=True)
    denom_key = db.Column(db.String(8), primary_key=True)
    denom_cents = db.Column(db.Integer, nullable=False)
    quantity = db.Column(db.Integer, nullable=False)


class CashEnvelope(db.Model):
    """The envelope a closed session's cash goes into, then into the safe."""
    __tablename__ = 'cash_envelopes'
    __table_args__ = (
        db.UniqueConstraint('number', name='uq_cash_envelopes_number'),
        db.UniqueConstraint('session_id', name='uq_cash_envelopes_session'),
    )

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    number = db.Column(db.Integer, db.Sequence('cash_envelope_number_seq'), nullable=False)
    session_id = db.Column(db.String(36), db.ForeignKey('cash_sessions.id'), nullable=False)
    declared_cents = db.Column(db.Integer, nullable=False)
    created_by = db.Column(db.String(36), db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    status = db.Column(db.String(12), server_default='IN_SAFE')
