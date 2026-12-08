import uuid
from datetime import datetime, timezone
from app.extensions import db

class Ticket(db.Model):
    __tablename__ = 'tickets'

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    resource_id = db.Column(db.String(36), db.ForeignKey('resources.id'))
    status = db.Column(db.String(10), default='OPEN')  # OPEN, CLOSED, VOID
    customer_name = db.Column(db.String(200))           # party/guest name
    opened_by = db.Column(db.String(36), db.ForeignKey('users.id'), nullable=False)
    opened_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    closed_by = db.Column(db.String(36), db.ForeignKey('users.id'))
    closed_at = db.Column(db.DateTime(timezone=True))
    ticket_type = db.Column(db.String(20), default='TABLE', nullable=False)  # TABLE, EXPRESS, DELIVERY
    rappi_order_id = db.Column(db.String(100))   # required when ticket_type=DELIVERY
    delivery_app = db.Column(db.String(20))      # RAPPI, UBER_EATS (DELIVERY only, 059)
    app_total_cents = db.Column(db.Integer)      # total on the app's ticket (059)
    payment_type = db.Column(db.String(20))  # CASH, CARD, EXTERNAL
    tendered_cents = db.Column(db.Integer)
    tip_cents = db.Column(db.Integer, default=0)
    tip_source = db.Column(db.String(10))           # CASH, CARD, SPLIT
    tip_cash_cents = db.Column(db.Integer)          # explicit cash portion (when SPLIT)
    tip_card_cents = db.Column(db.Integer)          # explicit card portion (when SPLIT)
    payment_type_2 = db.Column(db.String(10))   # optional second payment method
    tendered_cents_2 = db.Column(db.Integer)
    manual_discount_pct = db.Column(db.Integer, default=0)   # 0–100 manual % discount
    discount_reason     = db.Column(db.Text)                  # why (054)
    # Staff consumption (054): ticket_type STAFF, closed as STAFF_DONE.
    staff_user_id       = db.Column(db.String(36), db.ForeignKey('users.id'))
    staff_reason        = db.Column(db.Text)
    staff_authorized_by = db.Column(db.String(36), db.ForeignKey('users.id'))
    was_reopened = db.Column(db.Boolean, default=False)
    reopened_at = db.Column(db.DateTime(timezone=True))
    reopened_by = db.Column(db.String(36), db.ForeignKey('users.id'))
    edited_after_close = db.Column(db.Boolean, default=False)
    payment_requested = db.Column(db.Boolean, default=False)
    payment_requested_at = db.Column(db.DateTime(timezone=True))
    subtotal_cents = db.Column(db.Integer, default=0)
    discount_cents = db.Column(db.Integer, default=0)
    pool_time_cents = db.Column(db.Integer, default=0)
    total_cents = db.Column(db.Integer, default=0)
    version = db.Column(db.Integer, default=1)
    close_request_id = db.Column(db.String(64), nullable=True)  # Idempotency-Key of the close
    notes = db.Column(db.Text)

    opener = db.relationship('User', foreign_keys=[opened_by])
    closer = db.relationship('User', foreign_keys=[closed_by])
    line_items = db.relationship('TicketLineItem', backref='ticket', lazy='dynamic', cascade='all,delete-orphan')
    timer_sessions = db.relationship('PoolTimerSession', backref='ticket', lazy='dynamic', cascade='all,delete-orphan')
    applied_promos = db.relationship('LineItemPromotion', backref='ticket_ref', lazy='dynamic')
    loyalty_redemptions = db.relationship('TicketLoyaltyRedemption', lazy='select',
                                          order_by='TicketLoyaltyRedemption.created_at')

    def recalculate_totals(self):
        items = self.line_items.filter(TicketLineItem.status != 'VOIDED').all()
        self.subtotal_cents = sum(i.quantity * i.unit_price_cents for i in items)
        mod_total = sum(
            lim.price_cents
            for i in items
            for lim in i.modifiers
        )
        self.subtotal_cents += mod_total

        # Only count promotions still attached to a live line item. Voiding an
        # item does NOT delete its HAPPY_HOUR / ITEM_DISCOUNT rows (and
        # recompute_quantity_promos deliberately leaves them alone), so summing
        # applied_promos blindly kept applying the discount of a product that
        # was never served -- a phantom discount that silently undercharged the
        # customer. Ticket-level promos (no line_item_id) always count.
        active_item_ids = {i.id for i in items}
        discounts = sum(
            (p.discount_cents or 0)
            for p in self.applied_promos.all()
            if p.line_item_id is None or p.line_item_id in active_item_ids
        )
        # Loyalty rewards (frequenteasy). The hook runs only when the ticket
        # has redemptions, so every other ticket is computed exactly as before.
        # Rewards come after promotions and before the manual %, which is then
        # taken on what the rewards left.
        loyalty = 0
        manual_base = self.subtotal_cents
        if self.loyalty_redemptions:
            from app.services import loyalty_svc
            loyalty_svc.refresh_discounts(self)
            loyalty = loyalty_svc.counted_discount_cents(self)
            manual_base = max(0, self.subtotal_cents - loyalty)
        manual = round(manual_base * (self.manual_discount_pct or 0) / 100)
        self.discount_cents = discounts + loyalty + manual

        pool_total = sum(
            (s.charge_cents or 0)
            for s in self.timer_sessions.all()
            if s.charge_cents is not None and s.status != 'CANCELLED'
        )
        # A 100% manual discount covers the full visit — zero out pool time too
        if (self.manual_discount_pct or 0) >= 100:
            self.pool_time_cents = 0
        else:
            self.pool_time_cents = pool_total

        self.total_cents = max(0, self.subtotal_cents - self.discount_cents + self.pool_time_cents)

    def _staff_name(self):
        if not self.staff_user_id:
            return None
        from app.models.user import User
        u = User.query.get(self.staff_user_id)
        return u.name if u else None

    def to_dict(self, include_items=True, include_timer=True, waiting_list_entry=None):
        d = {
            'id': self.id,
            'ticket_type': self.ticket_type or 'TABLE',
            'rappi_order_id': self.rappi_order_id,
            'delivery_app': self.delivery_app,
            'app_total_cents': self.app_total_cents,
            'resource_id': self.resource_id,
            'resource_code': self.resource.code if self.resource else None,
            'resource_type': self.resource.type if self.resource else None,
            'status': self.status,
            'opened_by': self.opened_by,
            'opened_at': self.opened_at.isoformat() if self.opened_at else None,
            'closed_at': self.closed_at.isoformat() if self.closed_at else None,
            'payment_type': self.payment_type,
            'tendered_cents': self.tendered_cents,
            'tip_cents': self.tip_cents or 0,
            'tip_source': self.tip_source,
            'tip_cash_cents': self.tip_cash_cents,
            'tip_card_cents': self.tip_card_cents,
            'payment_type_2': self.payment_type_2,
            'tendered_cents_2': self.tendered_cents_2,
            'manual_discount_pct': self.manual_discount_pct or 0,
            'discount_reason': self.discount_reason,
            'staff_user_id': self.staff_user_id,
            'staff_name': self._staff_name(),
            'staff_reason': self.staff_reason,
            'was_reopened': self.was_reopened or False,
            'reopened_at': self.reopened_at.isoformat() if self.reopened_at else None,
            'edited_after_close': self.edited_after_close or False,
            'payment_requested': self.payment_requested or False,
            'payment_requested_at': self.payment_requested_at.isoformat() if self.payment_requested_at else None,
            'subtotal_cents': self.subtotal_cents,
            'discount_cents': self.discount_cents,
            'pool_time_cents': self.pool_time_cents,
            'total_cents': self.total_cents,
            'version': self.version,
            'notes': self.notes,
            'customer_name': self.customer_name,
        }
        # Additive: per-promotion breakdown so the receipt and the UI can show
        # which promotions produced discount_cents. Manual discounts are not
        # included here — they are already reported via manual_discount_pct.
        # Only built on detail payloads (include_items=True) to keep the list
        # endpoints free of an extra query per ticket.
        if include_items:
            promo_totals: dict = {}
            promo_by_line: dict = {}
            for lip in self.applied_promos.all():
                promo = lip.promotion
                entry = promo_totals.setdefault(lip.promotion_id, {
                    'promotion_id': lip.promotion_id,
                    'name': promo.name if promo else 'Promoción',
                    'promo_type': promo.promo_type if promo else None,
                    'discount_cents': 0,
                })
                entry['discount_cents'] += lip.discount_cents or 0
                if lip.line_item_id:
                    line = promo_by_line.setdefault(lip.line_item_id, {'total': 0, 'names': {}})
                    line['total'] += lip.discount_cents or 0
                    nm = promo.name if promo else 'Promoción'
                    line['names'][nm] = line['names'].get(nm, 0) + (lip.discount_cents or 0)
            d['applied_promotions'] = sorted(
                promo_totals.values(), key=lambda p: (-p['discount_cents'], p['name'])
            )
        if include_items:
            d['line_items'] = [i.to_dict(promo_info=promo_by_line.get(i.id)) for i in self.line_items.all()]
            # Loyalty rewards: name, reward, status, discount; never the PIN or key.
            from app.services.loyalty_svc import redemption_dict
            d['loyalty_redemptions'] = [redemption_dict(r) for r in self.loyalty_redemptions]
        if include_timer:
            d['timer_sessions'] = [s.to_dict() for s in self.timer_sessions.all()]
        # waiting_list_entry: pass in from the caller to avoid a per-ticket query.
        # If not provided, do a lazy lookup (single-ticket detail endpoints only).
        if waiting_list_entry is not None:
            wl = waiting_list_entry
        else:
            from app.models.waiting_list import WaitingListEntry
            from sqlalchemy import or_
            wl = WaitingListEntry.query.filter(
                or_(
                    WaitingListEntry.assigned_ticket_id == self.id,
                    WaitingListEntry.floor_ticket_id == self.id,
                ),
                WaitingListEntry.status.in_(['WAITING', 'SEATED'])
            ).first()
        d['waiting_list_entry'] = {
            'id': wl.id, 'party_name': wl.party_name, 'party_size': wl.party_size,
            'position': wl.position,
        } if wl else None
        return d


class TicketLineItem(db.Model):
    __tablename__ = 'ticket_line_items'

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    ticket_id = db.Column(db.String(36), db.ForeignKey('tickets.id'), nullable=False)
    menu_item_id = db.Column(db.String(36), db.ForeignKey('menu_items.id'), nullable=True)
    item_name = db.Column(db.String(100))
    quantity = db.Column(db.Integer, nullable=False, default=1)
    unit_price_cents = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(15), default='STAGED')
    routing_dest = db.Column(db.String(10), nullable=False)
    sent_at = db.Column(db.DateTime(timezone=True))
    served_at = db.Column(db.DateTime(timezone=True))
    voided_at = db.Column(db.DateTime(timezone=True))
    voided_by = db.Column(db.String(36), db.ForeignKey('users.id'))
    void_reason = db.Column(db.Text)
    void_disposition = db.Column(db.String(10))   # RETURNED / WASTED / NONE (048)
    # Cortesía (054): served free; prices zeroed, originals in comp_snapshot.
    comp_reason     = db.Column(db.Text)
    comped_by       = db.Column(db.String(36), db.ForeignKey('users.id'))
    comped_at       = db.Column(db.DateTime(timezone=True))
    comp_list_cents = db.Column(db.Integer)
    comp_snapshot   = db.Column(db.JSON)
    # Servir sin (066): [{'inventory_item_id', 'name'}] left out of this line.
    omitted_items   = db.Column(db.JSON, nullable=True)
    notes = db.Column(db.Text)
    sort_order = db.Column(db.Integer, default=0)
    cost_snapshot_cents = db.Column(db.Integer, nullable=True)
    needs_reprint = db.Column(db.Boolean, default=False, nullable=False)
    # Mobile idempotency key; unique per ticket via partial index (migration 002).
    client_request_id = db.Column(db.String(64), nullable=True)

    menu_item = db.relationship('MenuItem')
    modifiers = db.relationship('LineItemModifier', backref='line_item', cascade='all,delete-orphan')
    promos = db.relationship('LineItemPromotion', backref='line_item_ref', lazy='dynamic')

    def to_dict(self, promo_info=None):
        """Serialize the line item.

        promo_info: optional pre-computed {'total': cents, 'names': {name: cents}}
        supplied by Ticket.to_dict so the promotion rows are read once per
        ticket instead of once per line item. When omitted it is looked up.
        """
        if promo_info is None:
            promo_info = {'total': 0, 'names': {}}
            for lip in self.promos.all():
                promo_info['total'] += lip.discount_cents or 0
                nm = lip.promotion.name if lip.promotion else 'Promoción'
                promo_info['names'][nm] = promo_info['names'].get(nm, 0) + (lip.discount_cents or 0)
        promo_total = promo_info.get('total', 0)
        gross = (self.quantity or 0) * (self.unit_price_cents or 0)
        return {
            'id': self.id,
            'ticket_id': self.ticket_id,
            'menu_item_id': self.menu_item_id,
            'menu_item_name': self.menu_item.name if self.menu_item else self.item_name,
            'quantity': self.quantity,
            'unit_price_cents': self.unit_price_cents,
            'promo_discount_cents': promo_total,
            'net_cents': gross - promo_total,
            'promotions': [
                {'name': n, 'discount_cents': c}
                for n, c in sorted(promo_info.get('names', {}).items(),
                                   key=lambda kv: (-kv[1], kv[0]))
            ],
            'status': self.status,
            'routing_dest': self.routing_dest,
            'sent_at': self.sent_at.isoformat() if self.sent_at else None,
            'served_at': self.served_at.isoformat() if self.served_at else None,
            'voided_at': self.voided_at.isoformat() if self.voided_at else None,
            'void_reason': self.void_reason,
            'void_disposition': self.void_disposition,
            'comp_reason': self.comp_reason,
            'comped_at': self.comped_at.isoformat() if self.comped_at else None,
            'comp_list_cents': self.comp_list_cents,
            'notes': self.notes,
            'omitted_items': self.omitted_items or [],
            'needs_reprint': bool(self.needs_reprint),
            'client_request_id': self.client_request_id,
            'modifiers': [m.to_dict() for m in self.modifiers]
        }


class LineItemModifier(db.Model):
    __tablename__ = 'line_item_modifiers'

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    line_item_id = db.Column(db.String(36), db.ForeignKey('ticket_line_items.id'), nullable=False)
    modifier_id = db.Column(db.String(36), db.ForeignKey('modifiers.id'), nullable=False)
    name_snapshot = db.Column(db.String(100), nullable=False)
    price_cents = db.Column(db.Integer, default=0)

    modifier = db.relationship('Modifier')

    def to_dict(self):
        return {
            'id': self.id,
            'modifier_id': self.modifier_id,
            'name': self.name_snapshot,
            'price_cents': self.price_cents
        }


class LineItemPromotion(db.Model):
    __tablename__ = 'line_item_promotions'

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    line_item_id = db.Column(db.String(36), db.ForeignKey('ticket_line_items.id'))
    ticket_id = db.Column(db.String(36), db.ForeignKey('tickets.id'))
    promotion_id = db.Column(db.String(36), db.ForeignKey('promotions.id'), nullable=False)
    discount_cents = db.Column(db.Integer, nullable=False)
    applied_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    promotion = db.relationship('Promotion')


class PoolTimerSession(db.Model):
    __tablename__ = 'pool_timer_sessions'

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    ticket_id = db.Column(db.String(36), db.ForeignKey('tickets.id'), nullable=False)
    resource_id = db.Column(db.String(36), db.ForeignKey('resources.id'), nullable=False)
    start_time = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    end_time = db.Column(db.DateTime(timezone=True))
    status = db.Column(db.String(20), default='ACTIVE', nullable=False)  # ACTIVE, CANCELLED, COMPLETED
    cancelled_at = db.Column(db.DateTime(timezone=True))
    cancelled_by = db.Column(db.String(36), db.ForeignKey('users.id'))
    duration_seconds = db.Column(db.Integer)
    billing_mode = db.Column(db.String(20), nullable=False)
    rate_cents = db.Column(db.Integer, nullable=False)
    promo_free_seconds = db.Column(db.Integer, default=0)
    charge_cents = db.Column(db.Integer)
    is_manual_edit = db.Column(db.Boolean, default=False)
    manual_edit_reason = db.Column(db.Text)
    # Free table time given by a manager (055) -- a cortesía, not a promotion.
    manual_free_seconds = db.Column(db.Integer, nullable=False, default=0)
    manual_free_reason  = db.Column(db.Text)
    manual_free_by      = db.Column(db.String(36), db.ForeignKey('users.id'))
    manual_free_at      = db.Column(db.DateTime(timezone=True))

    resource = db.relationship('Resource')

    def effective_free_seconds(self, end_time=None) -> int:
        """Free seconds for billing: table baseline + promotion grant + the
        manual gift (055)."""
        return self._promo_free_seconds(end_time) + int(self.manual_free_seconds or 0)

    def _promo_free_seconds(self, end_time=None) -> int:
        """Config baseline + the derived POOL_TIME_FREE_MINUTES grant.

        Serialized so the client never has to re-derive promo eligibility; it
        only extrapolates forward from this value. Falls back to the stored
        baseline if the promotion layer is unavailable, so serialization can
        never break a ticket payload.
        """
        try:
            from app.services import promotion_svc
            return promotion_svc.free_seconds_for_session(
                self.ticket, self, end_time)
        except Exception:
            return int(self.promo_free_seconds or 0)

    def to_dict(self):
        return {
            'id': self.id,
            'ticket_id': self.ticket_id,
            'resource_id': self.resource_id,
            'resource_code': self.resource.code if self.resource else None,
            'status': self.status or 'ACTIVE',
            'start_time': self.start_time.isoformat() if self.start_time else None,
            'end_time': self.end_time.isoformat() if self.end_time else None,
            'duration_seconds': self.duration_seconds,
            'billing_mode': self.billing_mode,
            'rate_cents': self.rate_cents,
            'promo_free_seconds': self.promo_free_seconds,
            'promo_free_seconds_effective': self.effective_free_seconds(),
            'charge_cents': self.charge_cents,
            'is_manual_edit': self.is_manual_edit,
            'manual_edit_reason': self.manual_edit_reason,
            'manual_free_seconds': int(self.manual_free_seconds or 0),
            'manual_free_reason': self.manual_free_reason,
            # Running session: what closing now would charge (same rules as the close).
            'estimate_cents': self._estimate(),
        }

    def _estimate(self):
        if self.end_time is not None:
            return None
        from app.services.ticket_ops_svc import estimate
        return estimate(self)
