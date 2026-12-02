"""Loyalty (frequenteasy) endpoints for the owner: /api/v1/loyalty.

    GET  /settings            {enabled, base_url, api_key_set}   (never the key)
    PUT  /settings            {enabled?, base_url?, api_key?}    empty key keeps the old one
    POST /test                {ok, rewards_count} or {ok: false, message}
    GET  /rewards             frequenteasy rewards + their POS link (managers read only)
    PUT  /rewards/<id>        link a reward to a product / pool time / bill discount
    DELETE /rewards/<id>      remove the link
    GET  /review              rewards that need the owner (REVIEW / refused 'liberar')
    GET  /notices             new / renamed / gone rewards (managers too), from the hourly copy
    POST /rewards/<id>/ack    owner keeps a renamed reward's link, takes the new name
    POST /review/<id>/resolve {note}

Owner = ADMIN by the database and by the token (same rule as the license page).
Settings and the connection test work while loyalty is off; rewards and links
answer 409 LOYALTY_DISABLED. The review list stays open while off on purpose:
an owner who switched loyalty off must still be able to close old cases.

The API key is written to the settings table and never leaves it: no answer,
audit row, log line or socket event carries it. Nothing here emits a socket
event (the generic settings:changed event would carry the value).
"""
import logging
from urllib.parse import urlparse

from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt, get_jwt_identity, jwt_required

from app.extensions import db
from app.models.loyalty import LoyaltyOutbox, TicketLoyaltyRedemption
from app.models.setting import Setting
from app.models.user import User
from app.services import audit_svc, loyalty_client, loyalty_svc
from app.services.loyalty_svc import LoyaltyRefusal

log = logging.getLogger(__name__)

loyalty_bp = Blueprint('loyalty', __name__)

REVIEW_RESOLVED = loyalty_svc.REVIEW_RESOLVED


# ── helpers ───────────────────────────────────────────────────────────────────

def _is_owner() -> bool:
    user = db.session.get(User, get_jwt_identity())
    return bool(user and user.is_active and user.role == 'ADMIN'
                and get_jwt().get('role') == 'ADMIN')


def _is_manager_or_owner() -> bool:
    user = db.session.get(User, get_jwt_identity())
    role = get_jwt().get('role')
    return bool(user and user.is_active and user.role in ('MANAGER', 'ADMIN') and role == user.role)


def _forbidden():
    return jsonify({'error': 'FORBIDDEN', 'message': 'Solo el dueño puede hacer esto.'}), 403


def refusal_response(e: LoyaltyRefusal):
    status = {'LOYALTY_DISABLED': 409, 'DEMASIADOS_INTENTOS': 429, 'FORBIDDEN': 403}.get(e.code, 422)
    return jsonify(e.to_dict()), status


def disabled_response():
    return refusal_response(LoyaltyRefusal('LOYALTY_DISABLED'))


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _set(key: str, value: str):
    row = db.session.get(Setting, key)
    if row is None:
        db.session.add(Setting(key=key, value=value))
    else:
        row.value = value


def _scrub(text: str) -> str:
    """Remove the API key from a text that may echo it (belt and braces)."""
    key = loyalty_svc._setting('loyalty.api_key')
    text = str(text or '')
    return text.replace(key, '***') if key else text


def _settings_view() -> dict:
    return {'enabled': loyalty_svc.is_enabled(),
            'base_url': loyalty_svc._setting('loyalty.base_url'),
            'api_key_set': bool(loyalty_svc._setting('loyalty.api_key'))}


def _valid_base_url(url: str) -> bool:
    try:
        u = urlparse(url)
        host = u.hostname
        u.port  # noqa: B018 -- raises on a bad port
    except ValueError:
        return False
    if not host or u.username or u.password or u.query or u.fragment:
        return False
    if u.scheme == 'https':
        return True
    return u.scheme == 'http' and host in ('localhost', '127.0.0.1')


# ── settings ──────────────────────────────────────────────────────────────────

@loyalty_bp.route('/settings', methods=['GET'])
@jwt_required()
def get_settings():
    if not _is_owner():
        return _forbidden()
    return jsonify(_settings_view())


@loyalty_bp.route('/settings', methods=['PUT'])
@jwt_required()
def put_settings():
    if not _is_owner():
        return _forbidden()
    data = _body()
    before = _settings_view()

    def refuse(code, msg):
        db.session.rollback()
        return jsonify({'error': code, 'message': msg}), 422

    base_url = before['base_url']
    if 'base_url' in data:
        raw = data['base_url']
        if not isinstance(raw, str):
            return refuse('URL_INVALIDA', 'La dirección debe empezar con https://.')
        base_url = raw.strip().rstrip('/')
        if not _valid_base_url(base_url):
            return refuse('URL_INVALIDA', 'La dirección debe empezar con https://.')
    api_key = None
    if 'api_key' in data:
        raw = data['api_key']
        if raw is not None and not isinstance(raw, str):
            return refuse('LLAVE_INVALIDA', 'La llave no es válida.')
        raw = (raw or '').strip()
        if raw:
            if len(raw) > 500 or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in raw):
                return refuse('LLAVE_INVALIDA', 'La llave no es válida.')
            api_key = raw  # empty keeps the old one
    enabled = before['enabled']
    if 'enabled' in data:
        if not isinstance(data['enabled'], bool):
            return refuse('VALIDATION', 'enabled debe ser verdadero o falso.')
        enabled = data['enabled']
    key_set = bool(api_key) or before['api_key_set']
    if enabled and not (base_url and key_set):
        return refuse('NO_CONFIGURADO',
                      'Para activar la lealtad primero guarda la dirección y la llave.')

    if 'base_url' in data:
        _set('loyalty.base_url', base_url)
    if api_key:
        _set('loyalty.api_key', api_key)
    if 'enabled' in data:
        _set('loyalty.enabled', 'true' if enabled else 'false')
    after = {'enabled': enabled, 'base_url': base_url, 'api_key_set': key_set}
    audit_svc.log(get_jwt_identity(), 'LOYALTY_SETTINGS_CHANGED', 'loyalty_settings', 'loyalty',
                  before=before, after={**after, 'api_key_changed': bool(api_key)})
    db.session.commit()
    return jsonify(after)


@loyalty_bp.route('/test', methods=['POST'])
@jwt_required()
def test_connection():
    if not _is_owner():
        return _forbidden()
    try:
        client = loyalty_client.client_from_settings()
        rewards = client.rewards()
        if not isinstance(rewards, list):
            raise loyalty_client.FrequenteasyDown('bad shape')
    except loyalty_client.FrequenteasyDown:
        return jsonify({'ok': False, 'message': 'frequenteasy no responde.'})
    except loyalty_client.FrequenteasyError as e:
        if e.code == 'NO_CONFIGURADO':
            msg = 'La lealtad no está configurada.'
        elif e.status in (401, 403):
            msg = 'frequenteasy rechazó la llave.'
        else:
            msg = _scrub(e.message) or 'frequenteasy respondió con un error.'
        return jsonify({'ok': False, 'message': msg})
    loyalty_svc.cache_rewards(rewards)
    db.session.commit()
    return jsonify({'ok': True, 'rewards_count': len(rewards)})


# ── rewards and links ─────────────────────────────────────────────────────────

@loyalty_bp.route('/rewards', methods=['GET'])
@jwt_required()
def list_rewards():
    # Managers read the list (what each reward gives); only the owner edits.
    if not _is_manager_or_owner():
        return _forbidden()
    if not loyalty_svc.is_enabled():
        return disabled_response()
    stale = False
    rewards = None
    try:
        rewards = loyalty_client.client_from_settings().rewards()
        if isinstance(rewards, list):
            loyalty_svc.cache_rewards(rewards)
            db.session.commit()
            rewards = loyalty_svc.cached_rewards()
        else:
            rewards = None
    except (loyalty_client.FrequenteasyDown, loyalty_client.FrequenteasyError):
        rewards = None
    if rewards is None:
        stale = True
        rewards = loyalty_svc.cached_rewards() or []
    links = {l.reward_id: l for l in loyalty_svc.get_links()}
    out = []
    for r in rewards:
        rid = str(r.get('id'))
        link = links.pop(rid, None)
        out.append({'reward_id': rid, 'title': r.get('titulo') or (link.title if link else ''),
                    'active': r.get('activa') is not False, 'exists_in_frequenteasy': True,
                    'link': loyalty_svc.link_dict(link) if link else None, 'stale': stale,
                    'renamed_from': loyalty_svc.renamed_from(link, r)})
    for rid, link in links.items():  # linked here, gone (or unknown) in frequenteasy
        out.append({'reward_id': rid, 'title': link.title, 'active': False,
                    'exists_in_frequenteasy': False,
                    'link': loyalty_svc.link_dict(link), 'stale': stale, 'renamed_from': None})
    return jsonify(out)


@loyalty_bp.route('/notices', methods=['GET'])
@jwt_required()
def get_notices():
    """New, renamed and gone rewards for the ribbon, from the hourly copy
    (never a live call). Empty while loyalty is off."""
    if not _is_manager_or_owner():
        return _forbidden()
    return jsonify(loyalty_svc.reward_notices())


@loyalty_bp.route('/rewards/<reward_id>/ack', methods=['POST'])
@jwt_required()
def accept_reward_name(reward_id):
    """Owner: the link still fits the renamed reward; take the new name."""
    if not _is_owner():
        return _forbidden()
    link = loyalty_svc.accept_link_name(reward_id, get_jwt_identity())
    if link is None:
        db.session.rollback()
        return jsonify({'error': 'NO_ENCONTRADO', 'message': 'Esa recompensa no está ligada.'}), 404
    db.session.commit()
    return jsonify(loyalty_svc.link_dict(link))


@loyalty_bp.route('/rewards/<reward_id>', methods=['PUT'])
@jwt_required()
def put_reward_link(reward_id):
    if not _is_owner():
        return _forbidden()
    if not loyalty_svc.is_enabled():
        return disabled_response()
    data = _body()
    params = {k: data[k] for k in ('pct', 'amount_cents', 'cap_cents', 'free_minutes',
                                   'item_ids', 'category_id') if k in data}
    title = data.get('title')
    if not title:
        cached = next((r for r in (loyalty_svc.cached_rewards() or [])
                       if str(r.get('id')) == reward_id), None)
        title = (cached or {}).get('titulo')
    try:
        link = loyalty_svc.save_link(reward_id, title, data.get('kind'),
                                     user_id=get_jwt_identity(), **params)
        db.session.commit()
    except LoyaltyRefusal as e:
        db.session.rollback()
        return refusal_response(e)
    return jsonify(loyalty_svc.link_dict(link))


@loyalty_bp.route('/rewards/<reward_id>', methods=['DELETE'])
@jwt_required()
def delete_reward_link(reward_id):
    if not _is_owner():
        return _forbidden()
    if not loyalty_svc.is_enabled():
        return disabled_response()
    if not loyalty_svc.delete_link(reward_id, get_jwt_identity()):
        db.session.rollback()
        return jsonify({'error': 'NOT_FOUND', 'message': 'Esa recompensa no está ligada.'}), 404
    db.session.commit()
    return jsonify({'ok': True})


# ── owner review ──────────────────────────────────────────────────────────────

def _resolved_ids() -> set:
    return loyalty_svc.resolved_review_ids()


def _open_review_rows() -> list:
    done = _resolved_ids()
    return [r for r in loyalty_svc.review_items() if r.id not in done]


@loyalty_bp.route('/review', methods=['GET'])
@jwt_required()
def get_review():
    if not _is_owner():
        return _forbidden()
    rows = _open_review_rows()
    names = {u.id: u.name for u in User.query.filter(
        User.id.in_({r.created_by for r in rows})).all()} if rows else {}
    items = [{
        'id': r.id, 'ticket_id': r.ticket_id,
        'pin_hint': '••••' + str(r.pin or '')[-2:],
        'customer_name': r.customer_name, 'reward_title': r.reward_title,
        'created_by': names.get(r.created_by),
        'amount_cents': int(r.discount_cents or 0) or int(r.pool_saved_cents or 0),
        'status': r.status, 'review_reason': r.review_reason,
        'created_at': r.created_at.isoformat() if r.created_at else None,
    } for r in rows]
    pending = LoyaltyOutbox.query.filter(LoyaltyOutbox.done_at.is_(None))
    last = (pending.filter(LoyaltyOutbox.last_error.isnot(None))
            .order_by(LoyaltyOutbox.id.desc()).first())
    return jsonify({'items': items, 'pending_outbox': pending.count(),
                    'last_error': _scrub(last.last_error) if last else None})


@loyalty_bp.route('/review/<redemption_id>/resolve', methods=['POST'])
@jwt_required()
def resolve_review(redemption_id):
    if not _is_owner():
        return _forbidden()
    note = _body().get('note')
    note = note.strip() if isinstance(note, str) else ''
    if not note or len(note) > 500:
        return jsonify({'error': 'NOTA_REQUERIDA',
                        'message': 'Escribe una nota de cómo se resolvió (máx. 500 caracteres).'}), 422
    red = (TicketLoyaltyRedemption.query.filter_by(id=redemption_id)
           .with_for_update().first())
    if red is None or red.id not in {r.id for r in loyalty_svc.review_items()}:
        db.session.rollback()
        return jsonify({'error': 'NOT_FOUND', 'message': 'Ese caso no está en revisión.'}), 404
    if red.id in _resolved_ids():
        db.session.rollback()
        return jsonify({'error': 'YA_RESUELTO', 'message': 'Ese caso ya se marcó como resuelto.'}), 422
    audit_svc.log(get_jwt_identity(), REVIEW_RESOLVED, 'loyalty_redemption', red.id,
                  before=loyalty_svc.redemption_dict(red),
                  after={'resolved': True, 'note': note, 'review_reason': red.review_reason})
    db.session.commit()
    return jsonify({'ok': True})
