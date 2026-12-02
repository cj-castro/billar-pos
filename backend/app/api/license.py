"""License endpoints (/api/v1/license) and the enforcement hook.

Endpoints:
    GET  /api/v1/license          any logged-in user: stage, days_left, bar_name,
                                  clock_behind, perpetual; the owner (ADMIN) also
                                  gets install_id, paid_until, license_id.
    POST /api/v1/license          owner only, {code}: verify and store a license.
                                  200 with the new status, or 422 LICENSE_*.
                                  Audited (LICENSE_APPLIED).
    GET  /api/v1/license/export   owner only: a zip with one <table>.csv per
                                  table of schema public (schema_migrations left
                                  out). Audited (LICENSE_DATA_EXPORT).

Enforcement (license_guard, a before_request hook; there is NO switch to turn
it off: an env var or a setting would let any install skip its license):
    read_only  refuses only what starts a new day or a new ticket: opening the
               drawer, opening a ticket or a staff order, moving items to a NEW
               account, and seating a waiting party that has no open tab yet.
               Everything on what is already open keeps working: items, closing
               tickets, payments, closing the drawer, reports, settings.
    locked     refuses everything except OPTIONS, non-/api/ paths,
               /api/v1/health*, /api/v1/analytics/health, /api/v1/auth/*,
               /api/v1/venue and /api/v1/license* (so the owner can still log
               in, paste a code and download the data, and the updater's health
               check keeps working).
The hook reads license_svc.status() (cached 60 s) and never raises: on an
unexpected error it logs and lets the request through. A bug here must never
stop a paying bar.
"""
import logging
import tempfile
import zipfile
from datetime import datetime

from flask import Blueprint, jsonify, request, send_file
from flask_jwt_extended import get_jwt, get_jwt_identity, jwt_required

from ..extensions import db
from ..models.user import User
from ..services import audit_svc, license_svc

log = logging.getLogger(__name__)

license_bp = Blueprint('license', __name__)

PUBLIC_FIELDS = ('stage', 'days_left', 'bar_name', 'clock_behind', 'perpetual')
OWNER_FIELDS = PUBLIC_FIELDS + ('install_id', 'paid_until', 'license_id')

PASTE_MESSAGES = {
    'LICENSE_INVALID': ('El código no es válido. Revisa que lo copiaste completo.',
                        'The code is not valid. Check that you copied all of it.'),
    'LICENSE_OTHER_INSTALL': ('Este código es para otra instalación.',
                              'This code is for another installation.'),
    'LICENSE_OLDER': ('Este código es más antiguo que la licencia actual.',
                      'This code is older than the current license.'),
}

REFUSALS = {
    'LICENSE_READ_ONLY': (
        'La licencia está vencida: no se puede abrir la caja ni nuevas cuentas. Habla con el dueño.',
        "The license has expired: the drawer and new tickets can't be opened. Talk to the owner."),
    'LICENSE_LOCKED': (
        'Licencia vencida. El sistema está bloqueado hasta renovar la licencia.',
        'License expired. The system is locked until the license is renewed.'),
}


# ── helpers ──────────────────────────────────────────────────────────────────

def _is_owner() -> bool:
    """ADMIN by the database (the role in the token may be stale)."""
    user = User.query.get(get_jwt_identity())
    return bool(user and user.is_active and user.role == 'ADMIN' and get_jwt().get('role') == 'ADMIN')


def _forbidden():
    return jsonify({'error': 'FORBIDDEN', 'message': 'Solo el dueño puede hacer esto.'}), 403


def _view(st: dict, owner: bool) -> dict:
    return {k: st.get(k) for k in (OWNER_FIELDS if owner else PUBLIC_FIELDS)}


# ── endpoints ────────────────────────────────────────────────────────────────

@license_bp.route('', methods=['GET'])
@jwt_required()
def get_license():
    return jsonify(_view(license_svc.status(), _is_owner()))


@license_bp.route('', methods=['POST'])
@jwt_required()
def post_license():
    if not _is_owner():
        return _forbidden()
    data = request.get_json(silent=True)
    code = data.get('code') if isinstance(data, dict) else None
    try:
        if not isinstance(code, str) or not code.strip():
            raise license_svc.LicenseError('LICENSE_INVALID', 'no code given')
        st = license_svc.apply(code)
    except license_svc.LicenseError as exc:
        err = exc.code if exc.code in PASTE_MESSAGES else 'LICENSE_INVALID'
        es, en = PASTE_MESSAGES[err]
        log.info('license: paste refused (%s)', exc)
        return jsonify({'error': err, 'message': es, 'message_en': en}), 422

    # apply() stored the license on its own connection; the audit row goes
    # through the request's session. A failed audit must not hide that the
    # license was applied.
    try:
        audit_svc.log(get_jwt_identity(), 'LICENSE_APPLIED', 'license', None,
                      after={'license_id': st.get('license_id'), 'paid_until': st.get('paid_until'),
                             'install_id': st.get('install_id'), 'stage': st.get('stage')})
        db.session.commit()
    except Exception:                                        # noqa: BLE001
        db.session.rollback()
        log.exception('license: applied %s but the audit row could not be written', st.get('license_id'))
    return jsonify(_view(st, True))


@license_bp.route('/export', methods=['GET'])
@jwt_required()
def export_data():
    if not _is_owner():
        return _forbidden()
    from psycopg2 import sql
    from ..services import venue_svc

    out = tempfile.TemporaryFile()           # on disk: tables can be large
    tables = []
    raw = db.engine.raw_connection()
    try:
        cur = raw.cursor()
        # One snapshot for every table: the CSV files agree with each other.
        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
            "AND table_name <> 'schema_migrations' ORDER BY table_name")
        tables = [r[0] for r in cur.fetchall()]
        with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for table in tables:
                copy = sql.SQL('COPY public.{} TO STDOUT WITH CSV HEADER').format(sql.Identifier(table))
                with zf.open(f'{table}.csv', 'w', force_zip64=True) as member:
                    cur.copy_expert(copy.as_string(cur), member)
        cur.close()
        raw.rollback()
    except Exception:
        out.close()
        raise
    finally:
        raw.close()
    out.seek(0)

    audit_svc.log(get_jwt_identity(), 'LICENSE_DATA_EXPORT', 'license', None,
                  after={'tables': len(tables)})
    db.session.commit()

    day = datetime.now(venue_svc.bar_tz()).date().isoformat()
    return send_file(out, mimetype='application/zip', as_attachment=True,
                     download_name=f'licencia-datos-{day}.zip')


# ── enforcement hook ─────────────────────────────────────────────────────────

# Read-only refuses these endpoints outright (each one starts a day or a ticket).
READ_ONLY_ENDPOINTS = frozenset({
    'cash.open_session',          # POST /api/v1/cash/open
    'tickets.open_ticket',        # POST /api/v1/tickets
    'tickets.open_staff_ticket',  # POST /api/v1/tickets/staff
})
MOVE_ITEMS = 'tickets.move_items'            # POST /tickets/<id>/move-items
WAITLIST_ASSIGN = 'waiting_list.assign_entry'  # POST /waiting-list/<id>/assign


def _always_allowed(path: str) -> bool:
    if not path.startswith('/api/'):
        return True
    return (path.startswith('/api/v1/health')
            or path == '/api/v1/analytics/health'
            or path.startswith('/api/v1/auth/')
            or path in ('/api/v1/venue', '/api/v1/venue/')
            or path == '/api/v1/license' or path.startswith('/api/v1/license/'))


def _creates_ticket_or_day() -> bool:
    endpoint = request.endpoint or ''
    if endpoint in READ_ONLY_ENDPOINTS:
        return True
    if endpoint == MOVE_ITEMS:
        # move_items creates a new EXPRESS ticket when no target_ticket_id is given.
        data = request.get_json(silent=True)
        return isinstance(data, dict) and not data.get('target_ticket_id')
    if endpoint == WAITLIST_ASSIGN:
        # assign_entry relocates the party's tab when it has an OPEN floor
        # ticket; otherwise it opens a new ticket.
        from sqlalchemy import text
        entry_id = (request.view_args or {}).get('entry_id')
        with db.engine.connect() as conn:
            row = conn.execute(text(
                'SELECT t.status FROM waiting_list w '
                'LEFT JOIN tickets t ON t.id = w.floor_ticket_id WHERE w.id = :e'),
                {'e': entry_id}).fetchone()
        if row is None:
            return False                 # unknown entry: the view answers 404
        return row[0] != 'OPEN'
    return False


def _refuse(code: str):
    es, en = REFUSALS[code]
    return jsonify({'error': code, 'message': es, 'message_es': es, 'message_en': en}), 403


def license_guard():
    """before_request: refuse what the license stage does not allow. Never raises."""
    try:
        if request.method == 'OPTIONS' or _always_allowed(request.path or ''):
            return None
        stage = license_svc.status().get('stage')
        if stage == 'locked':
            return _refuse('LICENSE_LOCKED')
        if stage == 'read_only' and _creates_ticket_or_day():
            return _refuse('LICENSE_READ_ONLY')
    except Exception:                                        # noqa: BLE001
        log.exception('license: the check failed; letting %s %s through', request.method, request.path)
    return None
