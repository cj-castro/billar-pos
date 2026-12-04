from datetime import date, datetime, timezone
from flask import Blueprint, request, jsonify
from flask_jwt_extended import jwt_required, get_jwt, get_jwt_identity
from sqlalchemy import text
from app.extensions import db
from app.models.cash_session import CashEntry, CashEnvelope, CashSession, Expense, TipDebtMove, TipDistributionConfig
from app.models.ticket import Ticket
from app.models.resource import Resource
from app.services import audit_svc, cash_count_svc, cash_entry_svc, cash_handoff_svc, tip_debt_svc
from app.services.ticket_lookup_svc import receipt_code, can_edit_payment
from app.services.cash_count_svc import CountError

cash_bp = Blueprint('cash', __name__)


def _require_manager():
    claims = get_jwt()
    if claims.get('role') not in ('MANAGER', 'ADMIN'):
        return jsonify({'error': 'FORBIDDEN'}), 403
    return None


def _current_session():
    return CashSession.query.filter_by(status='OPEN').order_by(CashSession.opened_at.desc()).first()


def _lock_open_session(session_id):
    """Lock the session row (SELECT ... FOR UPDATE) and re-read it. Returns the
    session if it is still OPEN, else None. A second close that raced the first
    waits here, then sees CLOSED and gets 404 instead of closing it again."""
    s = (CashSession.query.filter_by(id=session_id)
         .with_for_update().populate_existing().first())
    return s if s is not None and s.status == 'OPEN' else None


def _json_body():
    """The JSON object sent, or None when the body is JSON but not an object
    (null, a list...). That used to crash with a 500; now it is a 422, and it
    never closes a drawer with no amount."""
    data = request.get_json()
    return data if isinstance(data, dict) else None


def _bad_body():
    return jsonify({'error': 'VALIDATION', 'message': 'Solicitud inválida'}), 422


def _count_error(err: CountError, field: str):
    body = {'error': err.code, 'message': cash_handoff_svc.message(err), 'field': field}
    if err.key is not None:
        body['key'] = err.key
    return jsonify(body), 422


def _count_required(message: str):
    return jsonify({'error': 'COUNT_REQUIRED', 'message': message}), 422


def _tips_paid_invalid():
    return jsonify({'error': 'VALIDATION', 'field': 'tips_paid_cents',
                    'message': 'Propinas pagadas inválidas.'}), 422


_TIPS_UNPAID_WITH_CASH = ('Quedan propinas sin pagar y en la caja hay billetes o monedas para pagarlas. '
                          'Paga las propinas con ese efectivo.')


def _tips_changed():
    return jsonify({'error': 'TIPS_CHANGED', 'field': 'tips_paid_cents',
                    'message': 'Las propinas cambiaron. Vuelve a cargar y cierra otra vez.'}), 422


# ── Blind count (batch C) ──────────────────────────────────────────────────────
# While a drawer is OPEN, a MANAGER does not see sales or expected cash: they
# count, submit the close, and only then see the expected amount and the
# difference. Showing "expected" next to the count box invites counting TO the
# number. Tips, the tip split and expenses stay visible (managers pay tips out
# and record expenses). Sales are owner-only anyway. The owner (ADMIN) always
# sees everything.
# Sales figures are owner-only (policy, Nov 2026): a manager never receives them,
# for an open OR a closed session. While the drawer is open a manager also does
# not get the expected cash / difference (blind count); after the close they do,
# because reconciling the drawer is their job.
_SALES_FIELDS = ('total_sales_cents', 'cash_sales_cents', 'card_sales_cents')
# The tips an open register projects to pay (tips_projected_*) reveal the
# expected cash whenever the drawer cannot cover the tips (projected paid =
# cash before tips), so they are blind too.
_BLIND_FIELDS = ('expected_cash_cents', 'cash_over_short_cents', 'tips_projected_paid_cents',
                 'tips_projected_pending_cents', 'tip_distribution_projected')
# Cash handoff (count by denomination): what stays in the drawer overnight is
# owner-only, for open AND closed sessions. The next manager counts the drawer
# blind at opening; knowing last night's "queda en caja" would let them count
# TO it. The envelope amount is owner-only too: a manager sees the counted cash
# of a closed session, and counted - envelope = what was left. A manager keeps
# envelope_number (to find the envelope), nothing else.
_OWNER_ONLY_FIELDS = ('opening_variance_cents', 'drawer_left_cents', 'envelope_declared_cents')


def _is_owner() -> bool:
    return get_jwt().get('role') == 'ADMIN'


def _is_blind(session) -> bool:
    return session is not None and session.status == 'OPEN' and not _is_owner()


def _strip_for_viewer(session, data: dict, has_envelope: bool = False) -> dict:
    """The single place that removes what this viewer may not see.

    has_envelope: the session was closed with a count by denomination. Its
    close note is then owner-only too. The server forces a note exactly when
    what stays in the drawer is not the fund, so the note usually says the
    amount ("solo dejé $1,800") -- the figure the next manager must not know.
    The owner keeps the note (it is also on the DRAWER_LEFT count)."""
    if _is_owner():
        return dict(data)
    drop = _SALES_FIELDS + _OWNER_ONLY_FIELDS + (_BLIND_FIELDS if _is_blind(session) else ())
    if has_envelope:
        drop += ('notes',)
    return {k: v for k, v in data.items() if k not in drop}


def _session_for_viewer(session) -> dict:
    """session.to_dict() for this viewer: a manager does not get the close
    note of a session that has an envelope (see _strip_for_viewer)."""
    data = session.to_dict()
    if _is_owner() or session.notes is None:
        return data
    has_envelope = db.session.query(
        CashEnvelope.query.filter_by(session_id=session.id).exists()).scalar()
    return _strip_for_viewer(session, data, has_envelope)


def _for_viewer(session, summary: dict) -> dict:
    return {**_strip_for_viewer(session, summary),
            'conteo_ciego': _is_blind(session), 'ventas_ocultas': not _is_owner()}


def _handoff_fields(sessions) -> dict:
    """{session_id: {opening_variance_cents, drawer_left_cents, envelope_number,
    envelope_declared_cents}} for each session. Values are null when unknown.

    opening_variance_cents = this session's OPENING count - the DRAWER_LEFT of
    the session right before it (by opened_at), if that one is CLOSED. Null
    when either count is missing (legacy open/close, or the first opening
    after the flag went on): null, never 0. Callers pass the result through
    _strip_for_viewer: all but envelope_number are owner-only."""
    sessions = [s for s in sessions if s is not None]
    if not sessions:
        return {}
    ids = [s.id for s in sessions]
    prev = {r.id: r.prev_id for r in db.session.execute(text("""
        SELECT s.id, p.id AS prev_id
        FROM cash_sessions s
        LEFT JOIN LATERAL (
            SELECT c.id, c.status FROM cash_sessions c
            WHERE c.opened_at < s.opened_at ORDER BY c.opened_at DESC LIMIT 1
        ) p ON p.status = 'CLOSED'
        WHERE s.id = ANY(:ids)"""), {'ids': ids})}
    opening = cash_handoff_svc.current_totals(ids, 'OPENING')
    left = cash_handoff_svc.current_totals(set(ids) | {p for p in prev.values() if p}, 'DRAWER_LEFT')
    envs = {e.session_id: e for e in CashEnvelope.query.filter(CashEnvelope.session_id.in_(ids)).all()}
    out = {}
    for sid in ids:
        before = left.get(prev.get(sid))
        env = envs.get(sid)
        out[sid] = {
            'opening_variance_cents': (opening[sid] - before
                                       if sid in opening and before is not None else None),
            'drawer_left_cents': left.get(sid),
            'envelope_number': env.number if env else None,
            'envelope_declared_cents': env.declared_cents if env else None,
        }
    return out


def _summary_for_viewer(session, tip_cfg) -> dict:
    """Session summary + the cash-handoff fields, stripped for this viewer."""
    summary = {**_build_summary(session, tip_cfg), **_handoff_fields([session])[session.id]}
    return _for_viewer(session, summary)


@cash_bp.route('/status', methods=['GET'])
@jwt_required()
def get_status():
    session = _current_session()
    open_tickets = 0
    ghost_tickets = 0
    if session:
        open_tickets = Ticket.query.filter(
            Ticket.status == 'OPEN',
            Ticket.opened_at >= session.opened_at
        ).count()
        # Ghosts: OPEN ticket but its resource is already AVAILABLE
        ghost_tickets = (Ticket.query
                         .join(Resource, Resource.id == Ticket.resource_id)
                         .filter(Ticket.status == 'OPEN',
                                 Resource.status == 'AVAILABLE',
                                 Ticket.opened_at >= session.opened_at)
                         .count())
    return jsonify({
        'open': session is not None,
        'session': _session_for_viewer(session) if session else None,
        'open_tickets_count': open_tickets,
        'ghost_tickets_count': ghost_tickets,
        # Count-by-denomination screen (web + mobile) reads these.
        'denominations': cash_count_svc.denominations(cash_handoff_svc.currency()),
        'fund_target_cents': cash_handoff_svc.fund_target_cents(),
        'count_by_denomination': cash_handoff_svc.count_required(),
    })


@cash_bp.route('/open', methods=['POST'])
@jwt_required()
def open_session():
    err = _require_manager()
    if err: return err
    user_id = get_jwt_identity()

    if _current_session():
        return jsonify({'error': 'SESSION_ALREADY_OPEN'}), 409

    # Body: {count: [{key, qty}]} (count by denomination) or the legacy
    # {opening_fund_cents}. With cash.count_by_denomination on, the legacy body
    # is refused. With it off, a body that has a count is still accepted and
    # the count is recorded (the count wins over opening_fund_cents).
    data = _json_body()
    if data is None:
        return _bad_body()
    has_count = data.get('count') is not None
    if not has_count and cash_handoff_svc.count_required():
        return _count_required(cash_handoff_svc.COUNT_REQUIRED_OPEN)
    lines = None
    if has_count:
        try:
            lines = cash_handoff_svc.parse(data['count'], cash_handoff_svc.currency())
        except CountError as e:
            return _count_error(e, 'count')

    session = CashSession(
        date=date.today(),
        opening_fund_cents=0 if has_count else data.get('opening_fund_cents', 0),
        opened_by=user_id,
    )
    db.session.add(session)
    if has_count:
        db.session.flush()
        cash_handoff_svc.record_open(session, lines, user_id)
    db.session.commit()
    return jsonify(session.to_dict()), 201


@cash_bp.route('/close', methods=['POST'])
@jwt_required()
def close_session():
    err = _require_manager()
    if err: return err
    user_id = get_jwt_identity()

    session = _current_session()
    if not session:
        return jsonify({'error': 'NO_OPEN_SESSION'}), 404

    # Block close if there are open tickets
    open_tickets = Ticket.query.filter(
        Ticket.status == 'OPEN',
        Ticket.opened_at >= session.opened_at
    ).count()
    if open_tickets:
        return jsonify({
            'error': 'OPEN_TICKETS',
            'message': f'No se puede cerrar la caja: hay {open_tickets} cuenta{"s" if open_tickets != 1 else ""} abierta{"s" if open_tickets != 1 else ""} pendiente{"s" if open_tickets != 1 else ""}. Ciérralas primero.'
        }), 409

    # Body: {count, drawer_left, notes} (count by denomination) or the legacy
    # {closing_cash_counted_cents, notes}. Same flag rules as open_session.
    data = _json_body()
    if data is None:
        return _bad_body()
    # Notes: text or nothing, stripped once. The same value goes on the
    # session and on the DRAWER_LEFT count. Anything else used to be a 500.
    notes = data.get('notes')
    if notes is not None and not isinstance(notes, str):
        return jsonify({'error': 'VALIDATION', 'message': 'La nota debe ser texto.', 'field': 'notes'}), 422
    notes = (notes or '').strip() or None
    has_count = data.get('count') is not None
    required = cash_handoff_svc.count_required()
    if not has_count and required:
        return _count_required(cash_handoff_svc.COUNT_REQUIRED_CLOSE)

    counted = left = None
    if has_count:
        cur = cash_handoff_svc.currency()
        try:
            counted = cash_handoff_svc.parse(data['count'], cur)
        except CountError as e:
            return _count_error(e, 'count')
        raw_left = data.get('drawer_left')
        try:
            left = cash_handoff_svc.parse([] if raw_left is None else raw_left, cur)
            cash_count_svc.split(counted, left)
        except CountError as e:
            return _count_error(e, 'drawer_left')
        left_total = cash_count_svc.total_cents(left, cur)
        target = cash_handoff_svc.fund_target_cents()
        # What should stay: the fund, or everything when the drawer holds less
        # than the fund (card tips are paid in cash from the drawer, so a slow
        # or card-heavy night can leave less). Leaving exactly that needs no note.
        should_stay = min(target, cash_count_svc.total_cents(counted, cur))
        if left_total != should_stay and not notes:
            return jsonify({
                'error': 'NOTE_REQUIRED',
                'message': (f'Lo que se queda en caja ({cash_handoff_svc.money(left_total)}) no es '
                            f'{cash_handoff_svc.money(should_stay)}'
                            + (f' (el fondo)' if should_stay == target else ' (todo lo que hay; no alcanza para el fondo)')
                            + '. Escribe una nota que explique por qué.'),
                'field': 'notes',
            }), 422

    # Tips paid (pending tips, 062). Only a count close with the switch on
    # sends them: the "count" is the drawer AFTER paying tips. A count close
    # without tips_paid_cents (the phone) and the legacy close count all tips
    # as paid, pending included, as before 062.
    tips_paid = None
    if has_count and required and 'tips_paid_cents' in data:
        tips_paid = data['tips_paid_cents']
        if not isinstance(tips_paid, int) or isinstance(tips_paid, bool) or tips_paid < 0:
            return _tips_paid_invalid()

    # Lock the row and re-check: the counts, the envelope and the session
    # update are written in this one transaction, at most once per session.
    session = _lock_open_session(session.id)
    if session is None:
        db.session.rollback()
        return jsonify({'error': 'NO_OPEN_SESSION'}), 404

    closed_at = datetime.now(timezone.utc)
    tonight_tips = sum((t.tip_cents or 0) for t in _session_tickets(session, closed_at))
    if tips_paid is not None:
        # Under the ledger lock, so the pending balance checked here is the
        # one record_close pays. `counted` is the drawer after paying tips:
        # tips may stay unpaid (a debt) only when no bill or coin left in it
        # is small enough to pay part of them (no change), or by centavos.
        # More than due means the tips changed while the manager was closing.
        tip_debt_svc.lock_ledger()
        due = tonight_tips + sum(tip_debt_svc.balances())
        tips_err = tip_debt_svc.paid_error(tips_paid, due, counted, cur)
        if tips_err:
            db.session.rollback()
            if tips_err == 'TIPS_UNPAID_WITH_CASH':
                return jsonify({'error': tips_err, 'message': _TIPS_UNPAID_WITH_CASH}), 422
            if tips_err == 'TIPS_CHANGED':
                return _tips_changed()
            return _tips_paid_invalid()

    envelope = None
    if has_count:
        envelope = cash_handoff_svc.record_close(session, counted, left, user_id, notes)
    else:
        session.closing_cash_counted_cents = data.get('closing_cash_counted_cents')
    tip_debt_svc.record_close(session, tonight_tips, tips_paid, user_id)
    session.notes = notes
    session.closed_by = user_id
    session.closed_at = closed_at
    session.status = 'CLOSED'
    db.session.commit()

    tip_cfg = TipDistributionConfig.query.get(1)
    out = {'session': session.to_dict(),
           'summary': _for_viewer(session, _build_summary(session, tip_cfg))}
    if envelope is not None:
        out['envelope'] = {
            'number': envelope.number,
            'declared_cents': envelope.declared_cents,
            'lines': cash_handoff_svc.rows(cash_count_svc.split(counted, left), cur),
        }
        drawer_left = {'total_cents': left_total, 'lines': cash_handoff_svc.rows(left, cur)}
        # The "queda en caja" figures are owner-only after the close. The
        # closing manager gets them here, only to print the slip that goes INTO
        # the envelope. GET /cash/sessions/<id>/slips returns them again to
        # that same manager until the next opening; after that, owner only.
        out['slip_drawer_left'] = drawer_left
        if _is_owner():
            out['drawer_left'] = drawer_left
    return jsonify(out)


@cash_bp.route('/sessions/<session_id>/recount', methods=['POST'])
@jwt_required()
def recount_session(session_id):
    """Owner-only correction of a count. Body: {kind, count, reason}. Appends a
    new count (the old one stays), rewrites the derived totals, audits it."""
    if not _is_owner():
        return jsonify({'error': 'FORBIDDEN', 'message': 'Solo el dueño puede corregir un conteo.'}), 403
    data = _json_body()
    if data is None:
        return _bad_body()
    kind = data.get('kind')
    if kind not in cash_handoff_svc.RECOUNT_KINDS:
        return jsonify({'error': 'VALIDATION', 'message': 'Tipo de conteo no válido.', 'field': 'kind'}), 422
    reason = data.get('reason')
    if not isinstance(reason, str) or not reason.strip():
        return jsonify({'error': 'REASON_REQUIRED', 'message': 'Escribe el motivo de la corrección.',
                        'field': 'reason'}), 422
    try:
        lines = cash_handoff_svc.parse(data.get('count'), cash_handoff_svc.currency())
    except CountError as e:
        return _count_error(e, 'count')
    session = (CashSession.query.filter_by(id=session_id)
               .with_for_update().populate_existing().first())
    if session is None:
        return jsonify({'error': 'NOT_FOUND'}), 404
    try:
        result = cash_handoff_svc.recount(session, kind, lines, reason, get_jwt_identity())
    except CountError as e:
        db.session.rollback()
        return _count_error(e, 'count')
    except cash_handoff_svc.RecountError as e:
        db.session.rollback()
        return jsonify({'error': e.code, 'message': e.message}), e.status
    audit_svc.log(get_jwt_identity(), 'CASH_RECOUNT', 'cash_session', session.id,
                  before={'kind': kind, **result['before']}, after={'kind': kind, **result['after']},
                  reason=result['reason'], ip_address=request.remote_addr)
    db.session.commit()
    tip_cfg = TipDistributionConfig.query.get(1)
    return jsonify({'session': _session_for_viewer(session),
                    'summary': _summary_for_viewer(session, tip_cfg)})


@cash_bp.route('/current/summary', methods=['GET'])
@jwt_required()
def current_summary():
    # Was readable by ANY logged-in user (a waiter's token could read the
    # night's sales). Money is manager/owner territory.
    err = _require_manager()
    if err: return err
    session = _current_session()
    if not session:
        return jsonify({'error': 'NO_OPEN_SESSION'}), 404
    tip_cfg = TipDistributionConfig.query.get(1)
    return jsonify({'session': _session_for_viewer(session),
                    'summary': _summary_for_viewer(session, tip_cfg)})


@cash_bp.route('/<session_id>/summary', methods=['GET'])
@jwt_required()
def session_summary(session_id):
    err = _require_manager()
    if err: return err
    session = CashSession.query.get_or_404(session_id)
    tip_cfg = TipDistributionConfig.query.get(1)
    return jsonify({'session': _session_for_viewer(session),
                    'summary': _summary_for_viewer(session, tip_cfg)})


@cash_bp.route('/sessions', methods=['GET'])
@jwt_required()
def list_sessions():
    err = _require_manager()
    if err: return err
    from app.models.user import User
    sessions = CashSession.query.order_by(CashSession.opened_at.desc()).limit(30).all()
    names = {u.id: u.name for u in User.query.filter(User.id.in_(
        {s.opened_by for s in sessions} | {s.closed_by for s in sessions if s.closed_by})).all()}
    handoff = _handoff_fields(sessions)
    out = []
    for s in sessions:
        d = {**s.to_dict(), **handoff[s.id]}
        d['opened_by_name'] = names.get(s.opened_by)
        d['closed_by_name'] = names.get(s.closed_by)
        # History shows each close's result (over/short) -- the record that
        # makes a pattern of shortages visible. Open sessions stay blind.
        if s.status == 'CLOSED' and s.closing_cash_counted_cents is not None:
            summ = _build_summary(s)
            d['expected_cash_cents'] = summ['expected_cash_cents']
            d['cash_over_short_cents'] = summ['cash_over_short_cents']
        out.append(_strip_for_viewer(s, d, has_envelope=d['envelope_number'] is not None))
    return jsonify(out)


_REPRINT_FORBIDDEN = 'Solo el dueño puede reimprimir estos comprobantes.'


@cash_bp.route('/sessions/<session_id>/slips', methods=['GET'])
@jwt_required()
def session_slips(session_id):
    """The two close slips (Sobre #N and Queda en caja), for a reprint.

    ADMIN: always. MANAGER: only the manager who closed this session, and only
    until the next session opens. After that the next manager has counted the
    drawer and the "queda en caja" figures are owner-only."""
    err = _require_manager()
    if err: return err
    session = CashSession.query.get(session_id)
    if session is None:
        return jsonify({'error': 'NOT_FOUND'}), 404
    if not _is_owner():
        reopened = session.closed_at is not None and db.session.query(
            CashSession.query.filter(CashSession.opened_at > session.closed_at).exists()).scalar()
        if session.closed_at is None or session.closed_by != get_jwt_identity() or reopened:
            return jsonify({'error': 'FORBIDDEN', 'message': _REPRINT_FORBIDDEN}), 403
    envelope = CashEnvelope.query.filter_by(session_id=session.id).first()
    if envelope is None:
        return jsonify({'error': 'NO_ENVELOPE', 'message': 'Esta caja no tiene sobre.'}), 404
    cur = cash_handoff_svc.currency()
    counted = cash_handoff_svc.count_lines(cash_handoff_svc.current_count(session.id, 'CLOSE'))
    left_count = cash_handoff_svc.current_count(session.id, 'DRAWER_LEFT')
    left = cash_handoff_svc.count_lines(left_count)
    return jsonify({
        'envelope': {
            'number': envelope.number,
            'declared_cents': envelope.declared_cents,
            'lines': cash_handoff_svc.rows(cash_count_svc.split(counted, left), cur),
        },
        'drawer_left': {
            'total_cents': left_count.total_cents if left_count else 0,
            'lines': cash_handoff_svc.rows(left, cur),
        },
        'session': {
            'date': session.date.isoformat() if session.date else None,
            'closed_at': session.closed_at.isoformat() if session.closed_at else None,
            'closed_by_name': session.closer.name if session.closer else None,
        },
    })


# ── Tip Distribution Config ────────────────────────────────────────────────────

@cash_bp.route('/tip-distribution', methods=['GET'])
@jwt_required()
def get_tip_distribution():
    cfg = TipDistributionConfig.query.get(1)
    if not cfg:
        cfg = TipDistributionConfig(id=1)
        db.session.add(cfg)
        db.session.commit()
    return jsonify(cfg.to_dict())


@cash_bp.route('/tip-distribution', methods=['PUT'])
@jwt_required()
def update_tip_distribution():
    err = _require_manager()
    if err: return err

    data = _json_body()
    if data is None:
        return _bad_body()
    floor = data.get('floor_pct', 30)
    bar = data.get('bar_pct', 40)
    kitchen = data.get('kitchen_pct', 30)

    # Each share is a whole number 0..100: a negative share would write a
    # negative area into the pending-tips ledger.
    for field, value in (('floor_pct', floor), ('bar_pct', bar), ('kitchen_pct', kitchen)):
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 100:
            return jsonify({'error': 'VALIDATION', 'field': field,
                            'message': 'Cada porcentaje debe ser un número entero entre 0 y 100.'}), 422

    if floor + bar + kitchen != 100:
        return jsonify({'error': 'Percentages must sum to 100'}), 422

    cfg = TipDistributionConfig.query.get(1)
    if not cfg:
        cfg = TipDistributionConfig(id=1)
        db.session.add(cfg)
    cfg.floor_pct = floor
    cfg.bar_pct = bar
    cfg.kitchen_pct = kitchen
    cfg.updated_at = datetime.now(timezone.utc)
    db.session.commit()
    return jsonify(cfg.to_dict())


# ── Pending tips (propinas pendientes) ─────────────────────────────────────────

@cash_bp.route('/tip-debt', methods=['GET'])
@jwt_required()
def get_tip_debt():
    """The tips owed to staff because the drawer could not pay them at a close.
    MANAGER or ADMIN see the balance per area; only ADMIN sees the moves."""
    err = _require_manager()
    if err: return err
    floor, bar, kitchen = tip_debt_svc.balances()
    body = {'balance_cents': floor + bar + kitchen, 'floor_cents': floor,
            'bar_cents': bar, 'kitchen_cents': kitchen}
    if get_jwt().get('role') == 'ADMIN':
        rows = (TipDebtMove.query.order_by(TipDebtMove.created_at.desc(), TipDebtMove.id.desc())
                .limit(50).all())
        body['moves'] = [m.to_dict() for m in rows]
    return jsonify(body)


@cash_bp.route('/tip-debt/payments', methods=['POST'])
@jwt_required()
def pay_tip_debt():
    """The owner pays pending tips. ADMIN only, with a manager PIN. The amount
    comes off each area in proportion to its balance.

    source: 'OUTSIDE' (default; money from outside the drawer: the owner's
    pocket or the safe) writes PAID_BY_OWNER with no session. 'DRAWER' (cash
    taken from the open register) writes PAID_FROM_DRAWER on that register,
    whose expected cash then subtracts it, so its close is not short."""
    if get_jwt().get('role') != 'ADMIN':
        return jsonify({'error': 'FORBIDDEN'}), 403
    from app.api.auth import verify_manager_pin
    user_id = get_jwt_identity()

    data = _json_body()
    if data is None:
        return _bad_body()
    amount = data.get('amount_cents')
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 1:
        return _tip_debt_amount_invalid()
    note = data.get('note')
    note = note.strip() if isinstance(note, str) else ''
    if not 1 <= len(note) <= 500:
        return jsonify({'error': 'VALIDATION', 'field': 'note',
                        'message': 'La nota es obligatoria (1 a 500 caracteres).'}), 422
    source = data.get('source')
    if source is None:
        source = 'OUTSIDE'
    if not isinstance(source, str) or source not in ('OUTSIDE', 'DRAWER'):
        return jsonify({'error': 'VALIDATION', 'field': 'source', 'message': 'Origen inválido.'}), 422
    if source == 'DRAWER' and _current_session() is None:
        return _tip_debt_no_open_session()

    pin = data.get('pin')
    approver = verify_manager_pin(pin) if isinstance(pin, str) else None
    if approver is None:
        audit_svc.log(user_id, 'TIP_DEBT_BAD_PIN', 'tip_debt', None, ip_address=request.remote_addr)
        db.session.commit()
        return jsonify({'error': 'INVALID_PIN', 'message': 'PIN incorrecto'}), 401

    # Lock order everywhere: session row, then ledger (as close_session).
    # DRAWER: lock the open register's row first; if it closed meanwhile, the
    # cash can no longer come from it. Then lock the ledger BEFORE reading the
    # balance, so a close that runs at the same time cannot spend the same
    # debt. OUTSIDE locks no cash_sessions row.
    session_id = None
    if source == 'DRAWER':
        current = _current_session()
        register = _lock_open_session(current.id) if current is not None else None
        if register is None:
            db.session.rollback()
            return _tip_debt_no_open_session()
        session_id = register.id
    tip_debt_svc.lock_ledger()
    bal = tip_debt_svc.balances()
    if amount > sum(bal):
        db.session.rollback()
        return _tip_debt_amount_invalid()
    f, b, k = tip_debt_svc.split_by_balance(amount, bal)
    kind = tip_debt_svc.PAID_FROM_DRAWER if source == 'DRAWER' else tip_debt_svc.PAID_BY_OWNER
    move = TipDebtMove(kind=kind, session_id=session_id,
                       floor_cents=-f, bar_cents=-b, kitchen_cents=-k, amount_cents=-amount,
                       note=note, created_by=user_id, authorized_by=approver.id)
    db.session.add(move)
    db.session.flush()
    db.session.refresh(move)
    audit_svc.log(user_id, 'TIP_DEBT_PAID_BY_OWNER', 'tip_debt_move', move.id,
                  after={**move.to_dict(), 'source': source}, ip_address=request.remote_addr)
    db.session.commit()
    return jsonify(move.to_dict()), 201


def _tip_debt_no_open_session():
    return jsonify({'error': 'NO_OPEN_SESSION',
                    'message': 'No hay caja abierta: este pago tiene que salir de fuera de la caja.'}), 422


def _tip_debt_amount_invalid():
    return jsonify({'error': 'VALIDATION', 'field': 'amount_cents',
                    'message': 'El monto debe ser entre $0.01 y lo pendiente.'}), 422


# ── Session Tickets ────────────────────────────────────────────────────────────

@cash_bp.route('/current/tickets', methods=['GET'])
@jwt_required()
def list_session_tickets():
    err = _require_manager()
    if err: return err
    session = _current_session()
    if not session:
        return jsonify([])
    tickets = Ticket.query.filter(
        Ticket.status == 'CLOSED',
        Ticket.closed_at >= session.opened_at,
    ).order_by(Ticket.closed_at.desc()).all()
    role = get_jwt().get('role')
    rows = []
    for t in tickets:
        row = _ticket_summary(t)
        # Not money, so it stays in blind mode too.
        row['can_edit_payment'] = can_edit_payment(t, role, session=session)
        rows.append(row)
    if _is_blind(session):
        # Per-ticket amounts + payment method would let the expected cash be
        # rebuilt by hand, defeating the blind count.
        rows = [{k: v for k, v in r.items() if k not in ('total_cents', 'payment_type')}
                for r in rows]
    return jsonify(rows)


def _ticket_summary(t: Ticket):
    return {
        'id': t.id,
        'code': receipt_code(t.id),
        'customer_name': t.customer_name,
        'resource_code': t.resource.code if t.resource else None,
        'resource_type': t.resource.type if t.resource else None,
        'status': t.status,
        'payment_type': t.payment_type,
        'total_cents': t.total_cents,
        'tip_cents': t.tip_cents or 0,
        'closed_at': t.closed_at.isoformat() if t.closed_at else None,
        'was_reopened': t.was_reopened or False,
    }


def _session_tickets(session: CashSession, until=None):
    """The CLOSED tickets of a session: opened at or after its opening and,
    when `until` is given (its closing time), at or before it.

    Tickets are attributed to the session in which they were OPENED,
    not when they were closed — so a ticket opened at 11 pm Sunday
    and closed at 1 am Monday belongs to Sunday's session.
    """
    tickets = Ticket.query.filter(
        Ticket.status == 'CLOSED',
        Ticket.opened_at >= session.opened_at,
    )
    if until:
        tickets = tickets.filter(Ticket.opened_at <= until)
    return tickets.all()


def _build_summary(session: CashSession, tip_cfg=None):
    """Compute reconciliation numbers for a cash session (tickets: see
    _session_tickets)."""
    tickets = _session_tickets(session, session.closed_at)

    cash_tickets = [t for t in tickets if t.payment_type == 'CASH']
    card_tickets = [t for t in tickets if t.payment_type == 'CARD']

    total_sales = sum(t.total_cents for t in tickets)
    total_tips = sum((t.tip_cents or 0) for t in tickets)

    # For split-payment tickets, split sales/tips by actual tendered amounts
    cash_sales = 0
    card_sales = 0
    cash_tips = 0
    card_tips = 0
    for t in tickets:
        tip = t.tip_cents or 0
        tip_src = t.tip_source  # CASH, CARD, SPLIT, or None
        if t.payment_type_2:
            # Split ticket — tendered_cents = first method, tendered_cents_2 = second method.
            # Correct approach: sale_per_method = tendered_per_method − tip_per_method
            # (avoids the cross-ratio bug where total_cents and grand have different tip bases)
            t1 = t.tendered_cents or 0
            t2 = t.tendered_cents_2 or 0
            first_is_cash = (t.payment_type == 'CASH')

            # Determine how the tip was collected per method
            if tip_src == 'CASH':
                t1_tip = tip if first_is_cash else 0
                t2_tip = 0 if first_is_cash else tip
            elif tip_src == 'CARD':
                t1_tip = 0 if first_is_cash else tip
                t2_tip = tip if first_is_cash else 0
            elif tip_src == 'SPLIT' and t.tip_cash_cents is not None:
                t1_tip = (t.tip_cash_cents or 0) if first_is_cash else (t.tip_card_cents or 0)
                t2_tip = tip - t1_tip
            else:  # SPLIT proportional or None
                grand = (t1 + t2) if (t1 + t2) > 0 else 1
                t1_tip = round(tip * t1 / grand)
                t2_tip = tip - t1_tip

            # Sale = tendered − tip (clamped to avoid negative on rounding edge cases)
            t1_sale = max(0, t1 - t1_tip)
            t2_sale = max(0, t2 - t2_tip)

            if first_is_cash:
                cash_sales += t1_sale
                card_sales += t2_sale
                cash_tips  += t1_tip
                card_tips  += t2_tip
            else:
                card_sales += t1_sale
                cash_sales += t2_sale
                card_tips  += t1_tip
                cash_tips  += t2_tip
        elif t.payment_type == 'CASH':
            cash_sales += t.total_cents
            # Honor explicit tip_source if set, else default to payment type
            if tip_src == 'CARD':
                card_tips += tip
            elif tip_src == 'SPLIT':
                cash_tips += tip // 2
                card_tips += tip - tip // 2
            else:
                cash_tips += tip
        else:
            card_sales += t.total_cents
            if tip_src == 'CASH':
                cash_tips += tip
            elif tip_src == 'SPLIT':
                cash_tips += tip // 2
                card_tips += tip - tip // 2
            else:
                card_tips += tip

    expenses = session.expenses.all()
    cash_expenses = sum(e.amount_cents for e in expenses if e.payment_method == 'CASH')
    card_expenses = sum(e.amount_cents for e in expenses if e.payment_method == 'CARD')
    total_expenses = cash_expenses + card_expenses

    # Bar policy (since 2026-04-26): all tips — both cash and card — are paid
    # out to staff in cash from the register at close. We auto-deduct the
    # tips so expected_cash reflects what should physically remain in the
    # drawer after tip payouts. This eliminates the daily phantom shortfall
    # that came from card tips leaving the register without a matching expense.
    #
    # Pending tips (062): tips the drawer could not pay are a debt, paid first
    # at the next close. tip_payout = tonight's tips + the debt carried in
    # (pending_in: the live balance while OPEN, the stored one once closed;
    # 0 for closes before 062). A close since 062 stores the tips actually
    # paid, and expected cash subtracts THAT (no false surplus when the
    # drawer could not cover the tips); a legacy close subtracts tip_payout;
    # an OPEN register subtracts the tips it projects to pay (below).
    if session.status == 'OPEN':
        debt = tip_debt_svc.balances()
        pending_in = sum(debt)
    else:
        pending_in = session.tips_pending_in_cents or 0
        debt = tip_debt_svc.balances_before_close(session) if pending_in else (0, 0, 0)
    tip_payout = total_tips + pending_in
    # Pending tips the owner paid with cash from THIS register before its
    # close (PAID_FROM_DRAWER). The cash left the drawer, and the close pays
    # that much less pending (pending_in above is already smaller), so expected
    # cash subtracts it, open or closed. A separate line on the corte; not part
    # of the signed tip slip. The analytics view subtracts the same.
    drawer_tips = tip_debt_svc.drawer_paid_cents(session.id)

    # Cash put into the drawer (from the safe, the owner, ...) counts too.
    entries = session.entries.order_by(CashEntry.created_at.desc()).all()
    cash_in = sum(e.amount_cents for e in entries)

    # What the drawer should hold before paying tips.
    cash_before_tips = (
        session.opening_fund_cents
        + cash_sales
        + cash_tips
        - cash_expenses
        - drawer_tips
        + cash_in
    )
    # Tips paid at the close. Closed: the stored tips paid (since 062), else
    # tip_payout (legacy). OPEN: a projection. The close pays what the
    # drawer holds, never more than is due, and the rest becomes debt, so an
    # open register must not assume every tip due is paid (fund 800, card
    # tips 985.20 read "expected -185.20"; the close pays 800, expected 0).
    # Unpaid tips below the smallest coin count as paid, as at the close.
    # tip_payout stays "all due": the close screen picks the bills from it.
    # Only a count close (switch on, a currency with bills and coins) can
    # leave tips pending; the legacy close pays everything due, so without
    # the count the projection is the old rule (all due paid, none pending).
    projected_paid = projected_pending = None
    if session.status == 'OPEN':
        if cash_handoff_svc.count_required():
            projected_paid, projected_pending = tip_debt_svc.projected_paid(
                tip_payout, cash_before_tips, tip_debt_svc.smallest_coin_cents())
        else:
            projected_paid, projected_pending = tip_payout, 0
        tips_out = projected_paid
    else:
        tips_out = session.tips_paid_cents if session.tips_paid_cents is not None else tip_payout
    expected_cash = cash_before_tips - tips_out
    cash_over_short = None
    if session.closing_cash_counted_cents is not None:
        cash_over_short = session.closing_cash_counted_cents - expected_cash

    # Tip distribution: the slip staff sign. floor/bar/kitchen_cents are what
    # each area is to be paid (open: tonight's share + its pending) or was
    # paid (closed since 062: adds up to tips_paid_cents); the *_pending_cents
    # are what each area is still owed after that close (null while open).
    # Closes before 062 keep the old split of tonight's tips.
    tip_distribution = tip_distribution_projected = None
    if tip_cfg:
        pct = (tip_cfg.floor_pct, tip_cfg.bar_pct, tip_cfg.kitchen_pct)
        pay, pend = tip_debt_svc.area_slip(session, total_tips, pct, debt)
        if pay is None:
            pay = tuple(round(total_tips * p / 100) for p in pct)
            total = total_tips
        else:
            total = sum(pay)
        tip_distribution = {
            'floor_pct': tip_cfg.floor_pct,
            'bar_pct': tip_cfg.bar_pct,
            'kitchen_pct': tip_cfg.kitchen_pct,
            'floor_cents': pay[0],
            'bar_cents': pay[1],
            'kitchen_cents': pay[2],
            'total_cents': total,
            'floor_pending_cents': pend[0] if pend else None,
            'bar_pending_cents': pend[1] if pend else None,
            'kitchen_pending_cents': pend[2] if pend else None,
            'pending_cents': sum(pend) if pend else None,
        }
        # OPEN register, owner only (blind): what each area would be paid
        # and still be owed if the close paid exactly projected_paid. The
        # same dry run record_close writes (tip_debt_svc.allocate).
        if projected_paid is not None:
            alloc = tip_debt_svc.allocate(total_tips, projected_paid, debt, pct)
            pay, pend = alloc['pay'], alloc['pending']
            tip_distribution_projected = {
                'floor_pct': tip_cfg.floor_pct,
                'bar_pct': tip_cfg.bar_pct,
                'kitchen_pct': tip_cfg.kitchen_pct,
                'floor_cents': pay[0],
                'bar_cents': pay[1],
                'kitchen_cents': pay[2],
                'total_cents': sum(pay),
                'floor_pending_cents': pend[0],
                'bar_pending_cents': pend[1],
                'kitchen_pending_cents': pend[2],
                'pending_cents': sum(pend),
            }

    return {
        'ticket_count': len(tickets),
        'total_sales_cents': total_sales,
        'total_tips_cents': total_tips,
        'cash_sales_cents': cash_sales,
        'card_sales_cents': card_sales,
        'cash_tips_cents': cash_tips,
        'card_tips_cents': card_tips,
        'total_expenses_cents': total_expenses,
        'cash_expenses_cents': cash_expenses,
        'card_expenses_cents': card_expenses,
        'tip_payout_cents': tip_payout,
        'tips_pending_in_cents': pending_in,
        'tips_paid_cents': session.tips_paid_cents,
        'tips_pending_after_cents': session.tips_pending_after_cents,
        'tips_debt_paid_from_drawer_cents': drawer_tips,
        'tips_projected_paid_cents': projected_paid,
        'tips_projected_pending_cents': projected_pending,
        'tip_debt': {'floor_cents': debt[0], 'bar_cents': debt[1], 'kitchen_cents': debt[2]},
        'opening_fund_cents': session.opening_fund_cents,
        'expected_cash_cents': expected_cash,
        'closing_cash_counted_cents': session.closing_cash_counted_cents,
        'cash_over_short_cents': cash_over_short,
        'expenses': [e.to_dict() for e in expenses],
        'cash_in_cents': cash_in,
        'cash_entries': [e.to_dict() for e in entries],
        'tip_distribution': tip_distribution,
        'tip_distribution_projected': tip_distribution_projected,
    }


# ── Expenses ──────────────────────────────────────────────────────────────────

@cash_bp.route('/current/expenses', methods=['GET'])
@jwt_required()
def list_current_expenses():
    session = _current_session()
    if not session:
        return jsonify([])
    return jsonify([e.to_dict() for e in session.expenses.order_by(Expense.created_at.desc()).all()])


@cash_bp.route('/current/expenses', methods=['POST'])
@jwt_required()
def add_expense():
    err = _require_manager()
    if err: return err
    user_id = get_jwt_identity()

    session = _current_session()
    if not session:
        return jsonify({'error': 'NO_OPEN_SESSION'}), 404

    data = request.get_json()
    if not data.get('amount_cents') or not data.get('payee') or not data.get('description'):
        return jsonify({'error': 'amount_cents, payee, description required'}), 422

    expense = Expense(
        session_id=session.id,
        amount_cents=data['amount_cents'],
        payment_method=data.get('payment_method', 'CASH'),
        payee=data['payee'],
        description=data['description'],
        created_by=user_id,
    )
    db.session.add(expense)
    db.session.commit()
    return jsonify(expense.to_dict()), 201


@cash_bp.route('/expenses/<expense_id>', methods=['DELETE'])
@jwt_required()
def delete_expense(expense_id):
    err = _require_manager()
    if err: return err
    expense = Expense.query.get_or_404(expense_id)
    user_id = get_jwt_identity()
    from app.services import audit_svc
    audit_svc.log(user_id, 'EXPENSE_DELETED', 'expense', expense_id, before=expense.to_dict())
    db.session.delete(expense)
    db.session.commit()
    return jsonify({'ok': True})


# ── Cash entries (cash put into the open drawer) ──────────────────────────────

@cash_bp.route('/current/entries', methods=['GET'])
@jwt_required()
def list_current_entries():
    err = _require_manager()
    if err: return err
    session = _current_session()
    if not session:
        return jsonify([])
    return jsonify([e.to_dict() for e in session.entries.order_by(CashEntry.created_at.desc()).all()])


@cash_bp.route('/current/entries', methods=['POST'])
@jwt_required()
def add_cash_entry():
    err = _require_manager()
    if err: return err
    from app.api.auth import verify_manager_pin
    user_id = get_jwt_identity()

    data = _json_body()
    if data is None:
        return _bad_body()
    amount, source, note, field = cash_entry_svc.validate(data)
    if field:
        return jsonify({'error': 'VALIDATION', 'field': field,
                        'message': cash_entry_svc.message(field, data)}), 422

    session = _current_session()
    if not session:
        return jsonify({'error': 'NO_OPEN_SESSION'}), 404

    pin = data.get('pin')
    approver = verify_manager_pin(pin) if isinstance(pin, str) else None
    if approver is None:
        audit_svc.log(user_id, 'CASH_ENTRY_BAD_PIN', 'cash_session', session.id,
                      ip_address=request.remote_addr)
        db.session.commit()
        return jsonify({'error': 'INVALID_PIN', 'message': 'PIN incorrecto'}), 401

    # Lock the session like close does, so an entry never lands on a session
    # that closed after we read it.
    session = _lock_open_session(session.id)
    if session is None:
        db.session.rollback()
        return jsonify({'error': 'NO_OPEN_SESSION'}), 404

    entry = CashEntry(session_id=session.id, amount_cents=amount, source=source,
                      note=note, created_by=user_id, authorized_by=approver.id)
    db.session.add(entry)
    db.session.flush()
    db.session.refresh(entry)
    audit_svc.log(user_id, 'CASH_ENTRY_ADDED', 'cash_entry', entry.id,
                  after=entry.to_dict(), ip_address=request.remote_addr)
    db.session.commit()
    return jsonify(entry.to_dict()), 201


@cash_bp.route('/entries/<entry_id>', methods=['DELETE'])
@jwt_required()
def delete_cash_entry(entry_id):
    if not _is_owner():
        return jsonify({'error': 'FORBIDDEN'}), 403
    entry = db.session.get(CashEntry, entry_id)
    if entry is None:
        return jsonify({'error': 'NOT_FOUND'}), 404
    audit_svc.log(get_jwt_identity(), 'CASH_ENTRY_DELETED', 'cash_entry', entry_id,
                  before=entry.to_dict(), ip_address=request.remote_addr)
    db.session.delete(entry)
    db.session.commit()
    return jsonify({'ok': True})

