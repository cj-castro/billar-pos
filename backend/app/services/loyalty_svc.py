"""Loyalty rewards from frequenteasy: reward links, PIN apply, discount math.

frequenteasy says WHO redeemed WHAT (a PIN -> a reward). This POS decides what
that reward gives: the owner links each frequenteasy reward once to a product,
free pool minutes or a discount on the bill (LoyaltyRewardLink). Applying a PIN
copies the link onto the ticket (TicketLoyaltyRedemption) so a later edit of
the link never changes a reward already given.

Money rules (all integer cents):
  * PRODUCT: one unit of an eligible line, 100%/pct or a fixed amount off,
    never more than that unit is worth after its line promotions. A line of
    quantity q carries at most q rewards.
  * BILL: pct (capped) or amount off food and drinks after promotions, never
    pool time, never more than what is left after the other rewards.
  * POOL: no cents here; free seconds through
    promotion_svc.free_seconds_for_session. The minutes are split over the
    sessions played from the moment the reward was applied, in start order:
    what one session does not use carries to the next (pool_allocation).

Only LINKED and UNCONFIRMED redemptions are recomputed; CONSUMED, RELEASED and
REVIEW keep the discount and target they had.

Services flush; the caller commits (audit rows ride the same transaction).
The frequenteasy API key never appears here: the client holds it.

Lifecycle (close, cancel, ...): the hooks only change rows and queue calls in
LoyaltyOutbox; process_outbox (the scheduler, every minute) does all HTTP, so a
frequenteasy outage never blocks a ticket.
"""
import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.loyalty import LoyaltyOutbox, LoyaltyRewardLink, TicketLoyaltyRedemption
from app.models.setting import Setting
from app.services import audit_svc, loyalty_client

log = logging.getLogger(__name__)

KINDS = ('PRODUCT', 'POOL', 'BILL')
# Statuses whose discount counts in the ticket total. REVIEW is included on
# purpose: the spec (goal 11) keeps the discount on the ticket while the owner
# reviews the case.
COUNTED = ('LINKED', 'UNCONFIRMED', 'CONSUMED', 'REVIEW')
# Statuses recomputed by refresh_discounts; everything else is frozen.
LIVE = ('LINKED', 'UNCONFIRMED')
NO_REWARD_TICKET_TYPES = ('DELIVERY', 'STAFF')
PIN_RE = re.compile(r'^[0-9]{6}$')

MESSAGES = {
    'LOYALTY_DISABLED': 'La lealtad no está activada.',
    'NO_CONFIGURADO': 'La lealtad no está configurada.',
    'PIN_INVALIDO': 'El PIN debe tener 6 dígitos.',
    'PIN_NO_ENCONTRADO': 'No existe ese PIN.',
    'YA_APLICADO': 'Ese PIN ya está aplicado en otra cuenta.',
    'NO_PENDIENTE': 'Ese canje venció o fue cancelado.',
    'SIN_LIGAR': 'Liga esta recompensa en Configuración → Lealtad.',
    'TICKET_NO_ADMITE': 'Las cuentas de entrega y de personal no aceptan recompensas.',
    'SIN_MESA': 'Esta recompensa es de tiempo de billar y la cuenta no tiene mesa.',
    'TICKET_NOT_OPEN': 'La cuenta ya está cerrada.',
    'FRECUENTEASY_NO_RESPONDE': 'frequenteasy no responde.',
    'FORBIDDEN': 'Solo un gerente o el dueño puede aplicar recompensas.',
    'NO_EN_COPIA': 'Esa recompensa no está en la copia guardada de frequenteasy.',
    'LINEA_INVALIDA': 'Ese producto no aplica para esta recompensa.',
    'NO_EDITABLE': 'Esta recompensa ya no se puede cambiar.',
    'RECOMPENSA_REGRESANDO': 'Se está regresando la recompensa; intenta en un minuto.',
}
REVIEW_RESOLVED = 'LOYALTY_REVIEW_RESOLVED'


class LoyaltyRefusal(Exception):
    """A refusal shown to staff as-is (Spanish). `extra` rides along in the
    API answer, e.g. {'offline_rewards': [...]} when frequenteasy is down."""

    def __init__(self, code: str, message: str | None = None, extra: dict | None = None):
        self.code = code
        self.message = message or MESSAGES.get(code, code)
        self.extra = dict(extra or {})
        super().__init__(f'{code}: {self.message}')

    def to_dict(self) -> dict:
        return {'error': self.code, 'message': self.message, **self.extra}


# ── settings ──────────────────────────────────────────────────────────────────

def _setting(key: str) -> str:
    row = db.session.get(Setting, key)
    return (row.value or '').strip() if row else ''


def is_enabled() -> bool:
    return _setting('loyalty.enabled').lower() in ('true', '1', 'yes', 'on')


def _require_enabled():
    if not is_enabled():
        raise LoyaltyRefusal('LOYALTY_DISABLED')


def cached_rewards():
    """frequenteasy's reward list as last fetched ([{id, titulo, activa}]),
    or None if it was never fetched."""
    raw = _setting('loyalty.rewards_cache')
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else None


def cache_rewards(rewards: list) -> None:
    """Keep a copy of GET /recompensas for offline apply. Caller commits."""
    clean = [{'id': str(r.get('id')), 'titulo': str(r.get('titulo') or ''),
              'activa': r.get('activa') is not False}
             for r in (rewards or []) if isinstance(r, dict) and r.get('id') is not None]
    _put_setting('loyalty.rewards_cache', json.dumps(clean, ensure_ascii=False))
    _put_setting('loyalty.rewards_checked_at', _utcnow().isoformat())


def _put_setting(key: str, value: str) -> None:
    row = db.session.get(Setting, key)
    if row is None:
        db.session.add(Setting(key=key, value=value))
    else:
        row.value = value


def refresh_rewards_cache() -> bool:
    """Hourly check: fetch GET /recompensas and save the copy the notices read.
    Does nothing while loyalty is off. Never raises; commits on success and
    returns False (copy and check time unchanged) when frequenteasy fails."""
    try:
        if not is_enabled():
            return False
        rewards = loyalty_client.client_from_settings().rewards()
        if not isinstance(rewards, list):
            return False
        cache_rewards(rewards)
        db.session.commit()
        return True
    except (loyalty_client.FrequenteasyDown, loyalty_client.FrequenteasyError) as e:
        db.session.rollback()
        log.info('loyalty rewards check: frequenteasy did not answer (%s)', type(e).__name__)
        return False
    except Exception:
        db.session.rollback()
        log.exception('loyalty rewards check failed')
        return False


def reward_notices() -> dict:
    """What the owner should look at, from the saved copy only (no network):
    active rewards with no link, links whose frequenteasy name changed since
    linking, and links whose reward frequenteasy no longer lists."""
    out = {'unlinked': [], 'renamed': [], 'gone': [], 'count': 0, 'checked_at': None}
    if not is_enabled():
        return out
    out['checked_at'] = _setting('loyalty.rewards_checked_at') or None
    cache = cached_rewards()
    if cache is None:
        return out
    by_id = {str(r.get('id')): r for r in cache}
    links = {l.reward_id: l for l in get_links()}
    for r in cache:
        rid = str(r.get('id'))
        if rid not in links and r.get('activa') is not False:
            out['unlinked'].append({'reward_id': rid, 'title': str(r.get('titulo') or '')})
    for rid, link in links.items():
        r = by_id.get(rid)
        if r is None:
            out['gone'].append({'reward_id': rid, 'title': link.title})
        elif renamed_from(link, r) is not None:
            out['renamed'].append({'reward_id': rid, 'old': link.title, 'new': str(r.get('titulo') or '')})
    out['unlinked'].sort(key=lambda x: (x['title'], x['reward_id']))
    out['count'] = len(out['unlinked']) + len(out['renamed']) + len(out['gone'])
    return out


def renamed_from(link, reward) -> 'str | None':
    """The name the link was made with, when frequenteasy's name is now different."""
    if link is None or not reward:
        return None
    now = str(reward.get('titulo') or '').strip()
    was = (link.title or '').strip()
    return was if now and was and now != was else None


def accept_link_name(reward_id, user_id):
    """The owner says the link still fits the renamed reward: keep the link,
    take frequenteasy's current name. Returns the link, or None if there is no
    link. Caller commits."""
    link = db.session.get(LoyaltyRewardLink, str(reward_id or ''))
    if link is None:
        return None
    r = next((x for x in (cached_rewards() or []) if str(x.get('id')) == link.reward_id), None)
    new = renamed_from(link, r)
    if new is None:
        return link
    before = link_dict(link)
    link.title = str(r.get('titulo')).strip()[:200]
    db.session.flush()
    audit_svc.log(user_id, 'LOYALTY_LINK_NAME_OK', 'loyalty_reward_link', link.reward_id,
                  before=before, after=link_dict(link))
    return link


# ── links ─────────────────────────────────────────────────────────────────────

_PARAMS = ('pct', 'amount_cents', 'cap_cents', 'free_minutes', 'item_ids', 'category_id')
_MAX_CENTS = 100_000_000  # $1,000,000: far above any real reward, far below int4


def _item_id_list(obj) -> list:
    raw = getattr(obj, 'item_ids', None)
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    return [str(x) for x in data] if isinstance(data, list) else []


def _invalid(msg: str):
    raise LoyaltyRefusal('LINK_INVALIDO', msg)


def _opt_int(value, name: str):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        _invalid(f'{name} debe ser un número entero.')
    return value


def save_link(reward_id, title, kind, **params) -> LoyaltyRewardLink:
    """Create or replace the link of one frequenteasy reward.

    params: pct, amount_cents, cap_cents, free_minutes, item_ids (list),
    category_id; optional user_id for the audit row. Validates the same shape
    as the DB CHECK so the owner gets LINK_INVALIDO, never an IntegrityError.
    Caller commits.
    """
    from app.models.menu import MenuCategory, MenuItem

    user_id = params.pop('user_id', None)
    unknown = sorted(set(params) - set(_PARAMS))
    if unknown:
        _invalid(f'Campo desconocido: {", ".join(unknown)}.')
    reward_id = str(reward_id or '').strip()
    title = str(title or '').strip()
    if not reward_id or len(reward_id) > 64:
        _invalid('Falta la recompensa de frequenteasy.')
    if not title or len(title) > 200:
        _invalid('Falta el nombre de la recompensa (máx. 200 caracteres).')
    if kind not in KINDS:
        _invalid('Elige qué da la recompensa: producto, tiempo de billar o descuento a la cuenta.')

    pct = _opt_int(params.get('pct'), 'El porcentaje')
    amount = _opt_int(params.get('amount_cents'), 'El monto')
    cap = _opt_int(params.get('cap_cents'), 'El máximo')
    minutes = _opt_int(params.get('free_minutes'), 'Los minutos')
    items = params.get('item_ids')
    category_id = params.get('category_id') or None

    if items is not None and not isinstance(items, (list, tuple)):
        _invalid('Los productos deben ser una lista.')
    items = list(dict.fromkeys(str(i) for i in (items or []) if i))
    if pct is not None and not 1 <= pct <= 100:
        _invalid('El porcentaje debe estar entre 1 y 100.')
    if amount is not None and not 0 < amount <= _MAX_CENTS:
        _invalid('El monto debe ser mayor que cero.')
    if cap is not None and not 0 < cap <= _MAX_CENTS:
        _invalid('El máximo debe ser mayor que cero (o déjalo vacío).')

    if kind in ('PRODUCT', 'BILL'):
        if (pct is None) == (amount is None):
            _invalid('Elige un porcentaje o un monto (uno de los dos).')
        if minutes is not None:
            _invalid('Los minutos de billar solo aplican a "Tiempo de billar".')
    if kind == 'PRODUCT':
        if cap is not None:
            _invalid('El máximo solo aplica a "Descuento a la cuenta".')
        if not items and not category_id:
            _invalid('Elige los productos o la categoría.')
        if items and MenuItem.query.filter(MenuItem.id.in_(items)).count() != len(items):
            _invalid('Uno de los productos no existe.')
        if category_id and db.session.get(MenuCategory, category_id) is None:
            _invalid('La categoría no existe.')
    elif kind == 'BILL':
        if amount is not None and cap is not None:
            _invalid('El máximo solo aplica a un descuento en porcentaje.')
    elif kind == 'POOL':
        if minutes is None or not 1 <= minutes <= 600:
            _invalid('Los minutos de billar deben estar entre 1 y 600.')
        if pct is not None or amount is not None or cap is not None:
            _invalid('"Tiempo de billar" solo lleva minutos.')
    if kind != 'PRODUCT' and (items or category_id):
        _invalid('Los productos solo aplican a "Producto".')

    link = db.session.get(LoyaltyRewardLink, reward_id)
    before = link_dict(link) if link else None
    if link is None:
        link = LoyaltyRewardLink(reward_id=reward_id)
        db.session.add(link)
    link.title = title
    link.kind = kind
    link.pct = pct
    link.amount_cents = amount
    link.cap_cents = cap if kind == 'BILL' else None
    link.free_minutes = minutes if kind == 'POOL' else None
    link.item_ids = json.dumps(items) if (kind == 'PRODUCT' and items) else None
    link.category_id = category_id if kind == 'PRODUCT' else None
    db.session.flush()
    if user_id:
        audit_svc.log(user_id, 'LOYALTY_LINK_SAVED', 'loyalty_reward_link', reward_id,
                      before=before, after=link_dict(link))
    return link


def delete_link(reward_id, user_id=None) -> bool:
    """Remove a link. Applied redemptions keep their own snapshot. Caller commits."""
    link = db.session.get(LoyaltyRewardLink, str(reward_id or ''))
    if link is None:
        return False
    before = link_dict(link)
    db.session.delete(link)
    db.session.flush()
    if user_id:
        audit_svc.log(user_id, 'LOYALTY_LINK_DELETED', 'loyalty_reward_link', before['reward_id'],
                      before=before)
    return True


def get_links() -> list:
    return LoyaltyRewardLink.query.order_by(LoyaltyRewardLink.title,
                                            LoyaltyRewardLink.reward_id).all()


def _money(cents: int) -> str:
    cents = int(cents or 0)
    pesos, rest = divmod(cents, 100)
    return f'${pesos:,}' + (f'.{rest:02d}' if rest else '')


def summary(obj) -> str:
    """Short Spanish text of what a link (or redemption snapshot) gives."""
    kind = obj.kind
    if kind == 'PRODUCT':
        if obj.pct is not None:
            return '1 producto gratis' if obj.pct >= 100 else f'{obj.pct}% de descuento en 1 producto'
        return f'{_money(obj.amount_cents)} de descuento en 1 producto'
    if kind == 'POOL':
        return f'{obj.free_minutes} min de billar'
    if kind == 'BILL':
        if obj.pct is not None:
            text = f'{obj.pct}% de la cuenta'
            return text + (f' (máx. {_money(obj.cap_cents)})' if obj.cap_cents is not None else '')
        return f'{_money(obj.amount_cents)} de la cuenta'
    return ''


def link_dict(link) -> dict:
    return {
        'reward_id': link.reward_id, 'title': link.title, 'kind': link.kind,
        'pct': link.pct, 'amount_cents': link.amount_cents, 'cap_cents': link.cap_cents,
        'free_minutes': link.free_minutes, 'item_ids': _item_id_list(link),
        'category_id': link.category_id, 'summary': summary(link),
        'products': _product_label(link) if link.kind == 'PRODUCT' else None,
    }


def offline_rewards() -> list:
    """Rewards a manager may apply while frequenteasy is down: the POS links,
    limited to rewards the saved copy of GET /recompensas still lists as active
    (all links if the copy was never saved)."""
    cache = cached_rewards()
    by_id = {str(r.get('id')): r for r in cache} if cache is not None else None
    out = []
    for link in get_links():
        title = link.title
        if by_id is not None:
            r = by_id.get(link.reward_id)
            if r is None or r.get('activa') is False:
                continue
            title = str(r.get('titulo') or '') or link.title
        out.append({'reward_id': link.reward_id, 'title': title, 'summary': summary(link)})
    return out


# ── checks ────────────────────────────────────────────────────────────────────

def _clean_pin(pin) -> str:
    pin = str(pin if pin is not None else '').strip()
    if not PIN_RE.match(pin):
        raise LoyaltyRefusal('PIN_INVALIDO')
    return pin


def _check_ticket(ticket):
    if ticket is None or ticket.status != 'OPEN':
        raise LoyaltyRefusal('TICKET_NOT_OPEN')
    if (ticket.ticket_type or 'TABLE') in NO_REWARD_TICKET_TYPES:
        raise LoyaltyRefusal('TICKET_NO_ADMITE')


def _require_manager(user_id):
    from app.models.user import User
    user = db.session.get(User, user_id) if user_id else None
    if user is None or not user.is_active or user.role not in ('MANAGER', 'ADMIN'):
        raise LoyaltyRefusal('FORBIDDEN')


def _product_label(link) -> str:
    from app.models.menu import MenuCategory, MenuItem
    names = []
    ids = _item_id_list(link)
    if ids:
        names += [m.name for m in MenuItem.query.filter(MenuItem.id.in_(ids))
                  .order_by(MenuItem.name).all()]
    if link.category_id:
        cat = db.session.get(MenuCategory, link.category_id)
        if cat is not None:
            names.append(cat.name)
    return ', '.join(names) or getattr(link, 'title', None) or getattr(link, 'reward_title', '') or ''


def _in_stock(menu_item) -> bool:
    """Same stock rule as adding the item to a ticket, with no side effects.

    check_stock_for_item without performed_by never converts stock, but it
    does take row locks; the savepoint rollback releases them at once so a
    PIN lookup (which then waits on frequenteasy) never blocks a sale.
    """
    from app.services import inventory_svc
    sp = db.session.begin_nested()
    try:
        return not inventory_svc.check_stock_for_item(menu_item, [], quantity=1)
    finally:
        sp.rollback()


def _availability_refusal(ticket, link):
    """None if the reward can be given on this ticket, else a LoyaltyRefusal."""
    if link.kind == 'POOL':
        res = getattr(ticket, 'resource', None)
        if res is None or res.type != 'POOL_TABLE':
            return LoyaltyRefusal('SIN_MESA')
        return None
    if link.kind == 'PRODUCT':
        from app.models.menu import MenuItem
        ids = _item_id_list(link)
        conds = []
        if ids:
            conds.append(MenuItem.id.in_(ids))
        if link.category_id:
            conds.append(MenuItem.category_id == link.category_id)
        candidates = []
        if conds:
            candidates = (MenuItem.query.filter(db.or_(*conds), MenuItem.is_active.is_(True))
                          .order_by(MenuItem.name, MenuItem.id).all())
        if not any(_in_stock(mi) for mi in candidates):
            return LoyaltyRefusal('NO_DISPONIBLE', f'No hay disponible: {_product_label(link)}.')
    return None


def resolved_review_ids(ids=None) -> set:
    """Redemption ids the owner marked resolved (audit LOYALTY_REVIEW_RESOLVED)."""
    from app.models.audit import AuditLog
    q = db.session.query(AuditLog.entity_id).filter(AuditLog.action == REVIEW_RESOLVED)
    if ids is not None:
        ids = [i for i in ids if i]
        if not ids:
            return set()
        q = q.filter(AuditLog.entity_id.in_(ids))
    return {r[0] for r in q.all()}


def _unresolved(rows) -> list:
    """Drop REVIEW rows the owner already resolved: they no longer block a PIN."""
    review = [r.id for r in rows if r.status == 'REVIEW']
    done = resolved_review_ids(review) if review else set()
    return [r for r in rows if r.id not in done]


def _release_pending(*, canje_id=None, pin=None) -> bool:
    """True while a 'liberar' for this canje (or PIN) is queued and not done.
    Re-applying meanwhile would be undone by that queued call in frequenteasy
    while the POS keeps the discount, so the re-apply waits for it."""
    q = (db.session.query(LoyaltyOutbox.id)
         .join(TicketLoyaltyRedemption, TicketLoyaltyRedemption.id == LoyaltyOutbox.redemption_id)
         .filter(LoyaltyOutbox.action == 'release', LoyaltyOutbox.done_at.is_(None)))
    if canje_id:
        q = q.filter(TicketLoyaltyRedemption.canje_id == canje_id)
    elif pin:
        q = q.filter(TicketLoyaltyRedemption.pin == pin)
    else:
        return False
    return q.first() is not None


def _canje_refusal(ticket, canje: dict, canje_id: str, pin: str):
    taken = (TicketLoyaltyRedemption.query
             .filter(TicketLoyaltyRedemption.canje_id == canje_id,
                     TicketLoyaltyRedemption.status.in_(COUNTED))
             .first()) if canje_id else None
    if taken is not None:
        return LoyaltyRefusal('YA_APLICADO')
    # A PIN applied offline has no canje_id yet (and the unique index skips
    # NULL): match it by PIN, or the same reward would be discounted twice.
    # REVIEW without a canje_id is an offline reward whose confirmation failed;
    # its discount still counts, so it blocks the PIN the same way -- until
    # the owner marks the case resolved.
    # A reward applied offline and then closed is CONSUMED with no canje_id
    # until the background confirmation runs: it blocks the PIN too.
    offline = _unresolved(TicketLoyaltyRedemption.query
                          .filter(TicketLoyaltyRedemption.pin == pin,
                                  TicketLoyaltyRedemption.canje_id.is_(None),
                                  TicketLoyaltyRedemption.status.in_(COUNTED))
                          .all())
    if offline:
        return LoyaltyRefusal('YA_APLICADO')
    # A reward taken off a ticket whose 'liberar' is still queued: frequenteasy
    # still says aplicado (maybe with this ticket as the reference), and the
    # queued call would set it pendiente after a new aplicar.
    if canje_id and _release_pending(canje_id=canje_id):
        return LoyaltyRefusal('RECOMPENSA_REGRESANDO')
    estado = str(canje.get('estado') or '').lower()
    if estado == 'pendiente':
        return None
    if estado == 'aplicado':
        # aplicar is idempotent for the same reference: a crash between
        # aplicar and our commit can be retried on the same ticket.
        if str(canje.get('referenciaExterna') or '') == str(ticket.id):
            return None
        return LoyaltyRefusal('YA_APLICADO')
    return LoyaltyRefusal('NO_PENDIENTE')


def _client():
    try:
        return loyalty_client.client_from_settings()
    except loyalty_client.FrequenteasyError:
        raise LoyaltyRefusal('NO_CONFIGURADO') from None


def _down():
    return LoyaltyRefusal('FRECUENTEASY_NO_RESPONDE',
                          extra={'offline_rewards': offline_rewards()})


def _fe_error(e) -> LoyaltyRefusal:
    if e.status == 404 or e.code == 'PIN_NO_ENCONTRADO':
        return LoyaltyRefusal('PIN_NO_ENCONTRADO')
    if e.code in ('YA_APLICADO', 'NO_PENDIENTE'):
        return LoyaltyRefusal(e.code)
    return LoyaltyRefusal(e.code or 'FRECUENTEASY_ERROR', e.message or None)


def _lookup(ticket, pin):
    _require_enabled()
    pin = _clean_pin(pin)
    _check_ticket(ticket)
    client = _client()
    try:
        canje = client.lookup(pin)
    except loyalty_client.FrequenteasyDown:
        raise _down() from None
    except loyalty_client.FrequenteasyError as e:
        raise _fe_error(e) from None
    if not isinstance(canje, dict) or not canje.get('id'):
        raise _down()

    canje_id = str(canje.get('id'))
    cliente = canje.get('cliente') if isinstance(canje.get('cliente'), dict) else {}
    recompensa = canje.get('recompensa') if isinstance(canje.get('recompensa'), dict) else {}
    reward_id = str(recompensa.get('id') or '')
    link = db.session.get(LoyaltyRewardLink, reward_id) if reward_id else None

    refusal = _canje_refusal(ticket, canje, canje_id, pin)
    if refusal is None and link is None:
        refusal = LoyaltyRefusal('SIN_LIGAR')
    if refusal is None:
        refusal = _availability_refusal(ticket, link)
    info = {
        'canje_id': canje_id,
        'customer_name': cliente.get('nombre'),
        'reward_id': reward_id,
        'reward_title': recompensa.get('titulo') or (link.title if link else None),
        'link': link_dict(link) if link else None,
        'available': refusal is None,
        'refusal': {'code': refusal.code, 'message': refusal.message} if refusal else None,
    }
    return info, link, client, pin


def lookup_pin(ticket, pin) -> dict:
    """Ask frequenteasy about a PIN and say whether it can go on this ticket.
    Never calls aplicar."""
    info, _link, _client_, _pin = _lookup(ticket, pin)
    return info


# ── apply ─────────────────────────────────────────────────────────────────────

def _new_redemption(ticket, link, *, pin, status, user_id, canje_id=None,
                    customer_name=None, reward_title=None) -> TicketLoyaltyRedemption:
    return TicketLoyaltyRedemption(
        ticket_id=ticket.id, canje_id=canje_id, pin=pin,
        customer_name=(customer_name or None) and str(customer_name)[:200],
        reward_id=link.reward_id, reward_title=str(reward_title or link.title)[:200],
        kind=link.kind, pct=link.pct, amount_cents=link.amount_cents,
        cap_cents=link.cap_cents, free_minutes=link.free_minutes,
        item_ids=link.item_ids, category_id=link.category_id,
        status=status, created_by=user_id, discount_cents=0,
        # Explicit (not now()): two rewards in one transaction must still have
        # a stable order, because the earlier one gets the first unit.
        created_at=datetime.now(timezone.utc),
    )


def _attach(ticket, red):
    """Insert the redemption and recompute the ticket."""
    try:
        with db.session.begin_nested():
            db.session.add(red)
    except IntegrityError:
        raise LoyaltyRefusal('YA_APLICADO') from None
    # Reload the collection so the totals hook sees the new row exactly once.
    db.session.expire(ticket, ['loyalty_redemptions'])
    ticket.recalculate_totals()
    ticket.version = (ticket.version or 0) + 1


def apply_pin(ticket, pin, user_id) -> TicketLoyaltyRedemption:
    """Look the PIN up, check it, aplicar(ref = ticket id), store it LINKED.
    Caller commits."""
    _require_manager(user_id)
    info, link, client, pin = _lookup(ticket, pin)
    if info['refusal']:
        raise LoyaltyRefusal(info['refusal']['code'], info['refusal']['message'])
    try:
        client.apply(info['canje_id'], str(ticket.id))
    except loyalty_client.FrequenteasyDown:
        # A timeout may hide an aplicar that did go through. liberar carries no
        # ticket reference, so release only after a fresh lookup shows the reward
        # applied to THIS ticket. If that lookup fails too, do nothing: a retry
        # on this ticket recovers through the idempotent aplicar.
        release_if_ours(client, pin, info['canje_id'], ticket.id)
        raise _down() from None
    except loyalty_client.FrequenteasyError as e:
        raise _fe_error(e) from None

    try:
        red = _new_redemption(ticket, link, pin=pin, status='LINKED', user_id=user_id,
                              canje_id=info['canje_id'], customer_name=info['customer_name'],
                              reward_title=info['reward_title'])
        _attach(ticket, red)
        audit_svc.log(user_id, 'LOYALTY_APPLIED', 'ticket', ticket.id, after=redemption_dict(red))
    except LoyaltyRefusal:
        # YA_APLICADO here means another row already holds this canje: that
        # row owns the reward in frequenteasy, so it must NOT be released.
        raise
    except Exception:
        # aplicar already succeeded in frequenteasy but the POS could not store
        # it: give the reward back so the customer does not lose it.
        release_quietly(client, info['canje_id'])
        raise
    return red


def release_if_ours(client, pin, canje_id, ticket_id) -> bool:
    """liberar only when frequenteasy says this canje is aplicado with our
    ticket as the reference. Never raises; any doubt means no release."""
    try:
        c = client.lookup(pin)
    except Exception as e:  # noqa: BLE001
        log.error('loyalty: could not re-check canje %s (%s); not releasing',
                  canje_id, type(e).__name__)
        return False
    if (isinstance(c, dict) and str(c.get('id')) == str(canje_id)
            and c.get('estado') == 'aplicado'
            and c.get('referenciaExterna') == str(ticket_id)):
        return release_quietly(client, canje_id)
    return False


def release_quietly(client, canje_id) -> bool:
    """Best-effort 'liberar' on an error path. Never raises, never logs the key
    (the exception text of the client never carries it)."""
    try:
        client.release(canje_id)
        return True
    except Exception as e:  # noqa: BLE001
        log.error('loyalty: could not release canje %s after a failure (%s)',
                  canje_id, type(e).__name__)
        return False


def apply_offline(ticket, pin, reward_id, user_id) -> TicketLoyaltyRedemption:
    """frequenteasy is down: apply a reward from the saved copy, UNCONFIRMED,
    and queue a 'confirm' for the background sender. Manager only. Caller commits."""
    _require_enabled()
    pin = _clean_pin(pin)
    _check_ticket(ticket)
    _require_manager(user_id)
    reward_id = str(reward_id or '')
    offered = {r['reward_id']: r for r in offline_rewards()}
    link = db.session.get(LoyaltyRewardLink, reward_id) if reward_id else None
    if link is None:
        raise LoyaltyRefusal('SIN_LIGAR')
    if reward_id not in offered:
        raise LoyaltyRefusal('NO_EN_COPIA')
    dup = _unresolved(TicketLoyaltyRedemption.query
                      .filter(TicketLoyaltyRedemption.pin == pin,
                              db.or_(TicketLoyaltyRedemption.status.in_(LIVE),
                                     db.and_(TicketLoyaltyRedemption.canje_id.is_(None),
                                             TicketLoyaltyRedemption.status.in_(COUNTED))))
                      .all())
    if dup:
        raise LoyaltyRefusal('YA_APLICADO')
    if _release_pending(pin=pin):
        raise LoyaltyRefusal('RECOMPENSA_REGRESANDO')
    refusal = _availability_refusal(ticket, link)
    if refusal is not None:
        raise refusal

    red = _new_redemption(ticket, link, pin=pin, status='UNCONFIRMED', user_id=user_id,
                          reward_title=offered[reward_id]['title'])
    _attach(ticket, red)
    db.session.add(LoyaltyOutbox(redemption_id=red.id, action='confirm'))
    db.session.flush()
    audit_svc.log(user_id, 'LOYALTY_APPLIED_OFFLINE', 'ticket', ticket.id,
                  after=redemption_dict(red))
    return red


# ── discount math ─────────────────────────────────────────────────────────────

def _sort_key(red):
    return (red.created_at or datetime.min.replace(tzinfo=timezone.utc), red.id or '')


def _line_order(line):
    sent = line.sent_at or datetime.max.replace(tzinfo=timezone.utc)
    return (sent, line.sort_order or 0, line.id)


def _ticket_lines(ticket):
    from app.models.ticket import TicketLineItem
    lines = ticket.line_items.filter(TicketLineItem.status != 'VOIDED').all()
    return sorted(lines, key=_line_order)


def _line_promos(ticket, live_ids: set):
    """({line_id: promo cents}, total promo cents) -- the same rows
    Ticket.recalculate_totals counts."""
    per_line, total = Counter(), 0
    for p in ticket.applied_promos.all():
        if p.line_item_id is None or p.line_item_id in live_ids:
            total += p.discount_cents or 0
            if p.line_item_id is not None:
                per_line[p.line_item_id] += p.discount_cents or 0
    return per_line, total


def _unit_values(lines, promo_by_line) -> dict:
    from app.services.comp_svc import line_value_cents
    out = {}
    for line in lines:
        q = max(1, int(line.quantity or 1))
        out[line.id] = max(0, line_value_cents(line) // q - promo_by_line.get(line.id, 0) // q)
    return out


def _eligible(red, line) -> bool:
    mid = line.menu_item_id
    if not mid:
        return False
    if mid in _item_id_list(red):
        return True
    if red.category_id:
        mi = line.menu_item
        return mi is not None and mi.category_id == red.category_id
    return False


def _product_discount(red, unit_value: int) -> int:
    if red.pct is not None:
        d = unit_value * int(red.pct) // 100
    else:
        d = int(red.amount_cents or 0)
    return max(0, min(unit_value, d))


def refresh_discounts(ticket) -> None:
    """Recompute discount_cents / target of LINKED and UNCONFIRMED rewards."""
    reds = sorted(ticket.loyalty_redemptions, key=_sort_key)
    if not reds:
        return
    lines = _ticket_lines(ticket)
    by_id = {line.id: line for line in lines}
    promo_by_line, promo_total = _line_promos(ticket, set(by_id))
    unit_value = _unit_values(lines, promo_by_line)

    # Units already taken by frozen rewards (consumed / under review).
    used = Counter(r.target_line_item_id for r in reds
                   if r.kind == 'PRODUCT' and r.status in COUNTED and r.status not in LIVE
                   and r.target_line_item_id)

    def fits(red, line):
        return (_eligible(red, line) and unit_value.get(line.id, 0) > 0
                and used[line.id] < int(line.quantity or 0))

    products = [r for r in reds if r.status in LIVE and r.kind == 'PRODUCT']
    assigned = {}
    # Pass 1: keep every current target that is still valid (the manager's pick).
    for r in products:
        line = by_id.get(r.target_line_item_id)
        if line is not None and fits(r, line):
            assigned[r.id] = line
            used[line.id] += 1
    # Pass 2: the rest take the earliest-added free unit, oldest reward first.
    for r in products:
        if r.id in assigned:
            continue
        for line in lines:
            if fits(r, line):
                assigned[r.id] = line
                used[line.id] += 1
                break
    for r in products:
        line = assigned.get(r.id)
        r.target_line_item_id = line.id if line is not None else None
        r.discount_cents = _product_discount(r, unit_value[line.id]) if line is not None else 0

    for r in reds:
        if r.status in LIVE and r.kind == 'POOL':
            r.target_line_item_id = None
            r.discount_cents = 0

    # BILL: food and drinks after promotions, after every other reward; the
    # rewards together never take more than that base.
    subtotal = sum(int(line.quantity or 0) * int(line.unit_price_cents or 0) for line in lines)
    subtotal += sum(int(m.price_cents or 0) for line in lines for m in line.modifiers)
    bills = [r for r in reds if r.status in LIVE and r.kind == 'BILL']
    taken = sum(int(r.discount_cents or 0) for r in reds
                if r.status in COUNTED and not (r.status in LIVE and r.kind == 'BILL'))
    remaining = max(0, subtotal - promo_total - taken)
    for r in bills:
        if r.pct is not None:
            d = remaining * int(r.pct) // 100
            if r.cap_cents is not None:
                d = min(d, int(r.cap_cents))
        else:
            d = min(int(r.amount_cents or 0), remaining)
        d = max(0, d)
        r.target_line_item_id = None
        r.discount_cents = d
        remaining -= d


def counted_discount_cents(ticket) -> int:
    return sum(int(r.discount_cents or 0) for r in ticket.loyalty_redemptions
               if r.status in COUNTED)


def choose_target(redemption, line_item_id, user_id=None) -> None:
    """Manager picks which eligible unit carries a PRODUCT reward. Caller commits."""
    from app.models.ticket import Ticket
    if redemption.status not in LIVE or redemption.kind != 'PRODUCT':
        raise LoyaltyRefusal('NO_EDITABLE')
    ticket = db.session.get(Ticket, redemption.ticket_id)
    if ticket is None or ticket.status != 'OPEN':
        raise LoyaltyRefusal('TICKET_NOT_OPEN')
    lines = _ticket_lines(ticket)
    line = next((x for x in lines if x.id == line_item_id), None)
    if line is None or not _eligible(redemption, line):
        raise LoyaltyRefusal('LINEA_INVALIDA')
    promo_by_line, _ = _line_promos(ticket, {x.id for x in lines})
    if _unit_values([line], promo_by_line)[line.id] <= 0:
        raise LoyaltyRefusal('LINEA_INVALIDA')
    others = sum(1 for r in ticket.loyalty_redemptions
                 if r.id != redemption.id and r.kind == 'PRODUCT' and r.status in COUNTED
                 and r.target_line_item_id == line.id)
    if others >= int(line.quantity or 0):
        raise LoyaltyRefusal('LINEA_INVALIDA', 'Ese producto ya lleva otra recompensa.')
    before_target = redemption.target_line_item_id
    redemption.target_line_item_id = line.id
    ticket.recalculate_totals()
    ticket.version = (ticket.version or 0) + 1
    audit_svc.log(user_id, 'LOYALTY_TARGET_CHANGED', 'ticket', ticket.id,
                  before={'redemption_id': redemption.id, 'target_line_item_id': before_target},
                  after={'redemption_id': redemption.id, 'target_line_item_id': line.id,
                         'discount_cents': int(redemption.discount_cents or 0)})


# ── pool time ─────────────────────────────────────────────────────────────────

def pool_seconds_for_ticket(ticket) -> int:
    return sum(int(r.free_minutes or 0) * 60 for r in (ticket.loyalty_redemptions or [])
               if r.kind == 'POOL' and r.status in COUNTED)


def _sessions(ticket) -> list:
    try:
        sessions = ticket.timer_sessions.all()
    except AttributeError:
        sessions = list(getattr(ticket, 'timer_sessions', []) or [])
    sessions = [s for s in sessions if s.status != 'CANCELLED' and s.start_time is not None]
    return sorted(sessions, key=lambda s: (s.start_time, s.id or ''))


def _counted_pools(ticket) -> list:
    return sorted((r for r in (getattr(ticket, 'loyalty_redemptions', None) or [])
                   if r.kind == 'POOL' and r.status in COUNTED and r.free_minutes),
                  key=_sort_key)


def _room_seconds(s) -> int:
    """Seconds an ended session can take from rewards: what was played minus
    the free seconds stored on the session itself (table baseline, manual
    gift). Only stored columns, so the split of a reward is the same every
    time it is computed (a change to them goes through resync_pool_charges)."""
    played = max(0, int((s.end_time - s.start_time).total_seconds()))
    return max(0, played - int(s.promo_free_seconds or 0) - int(s.manual_free_seconds or 0))


def _takes(redemption, s) -> bool:
    """The session was running when the reward was applied, or started later
    -- and, for a reward already used at a close (closed_at set), started
    before that close: a reopened ticket's new sessions never get the rest of
    a consumed reward (it stays as it was at close)."""
    applied = redemption.created_at
    if redemption.closed_at is not None and s.start_time >= redemption.closed_at:
        return False
    return applied is None or s.end_time is None or s.end_time >= applied


def pool_allocation(ticket, rewards=None, sessions=None) -> dict:
    """{redemption id: {session id: seconds}} for the POOL rewards that count.

    Rewards in the order they were applied; for each, the ticket's sessions
    (not cancelled) that were running at that moment or started later, in
    start order: an ended session takes at most what is still billable on it
    (_room_seconds, shared by the rewards), the running one takes the rest.
    A remainder no session took waits for the next session. Each second of a
    reward lands on one session only, and the result depends only on stored
    data, so an ended session's stored charge stays right.
    """
    sessions = _sessions(ticket) if sessions is None else sessions
    rewards = _counted_pools(ticket) if rewards is None else sorted(rewards, key=_sort_key)
    room, out = {}, {}
    for r in rewards:
        left = int(r.free_minutes or 0) * 60
        got = {}
        for s in sessions:
            if left <= 0:
                break
            if not _takes(r, s):
                continue
            if s.end_time is None:
                give = left
            else:
                if s.id not in room:
                    room[s.id] = _room_seconds(s)
                give = min(left, room[s.id])
                room[s.id] -= give
            if give > 0:
                got[s.id] = got.get(s.id, 0) + give
                left -= give
        out[r.id] = got
    return out


def _per_session(alloc: dict) -> Counter:
    total = Counter()
    for got in alloc.values():
        for sid, sec in got.items():
            total[sid] += sec
    return total


def anchor_session(ticket, redemption, sessions=None):
    """The first session that takes this POOL reward's minutes, or None when
    no session does yet (every session ended before the reward was applied:
    the minutes wait for the next session)."""
    sessions = _sessions(ticket) if sessions is None else sessions
    got = pool_allocation(ticket, sessions=sessions).get(redemption.id) or {}
    return next((s for s in sessions if got.get(s.id)), None)


def session_free_seconds(ticket, session) -> int:
    """Reward seconds this session takes (pool_allocation)."""
    pools = _counted_pools(ticket)
    if not pools or session is None:
        return 0
    alloc = pool_allocation(ticket, pools)
    return sum(got.get(session.id, 0) for got in alloc.values())


def pool_split(ticket) -> dict:
    """{session id: reward seconds} as of now; {} (no query) when the ticket
    has no POOL reward. Take it before a change, then resync_pool_charges."""
    if not any(r.kind == 'POOL' for r in (getattr(ticket, 'loyalty_redemptions', None) or [])):
        return {}
    return dict(_per_session(pool_allocation(ticket)))


def resync_pool_charges(ticket, before: dict, user_id=None, skip=(), paid=False) -> list:
    """Recompute the stored charge of every ended session whose reward
    seconds changed since `before` (pool_split). A stopped session's charge
    is stored at stop and the ticket total adds the stored value, so giving a
    reward back (or changing what a session can take) must rewrite it, or the
    customer keeps the minutes. Returns the sessions changed; the caller
    recalculates the ticket totals. paid=True (a closed, paid bill): never
    rewrite a charge; a difference is only logged."""
    from app.services import billing
    if not before and not any(r.kind == 'POOL' for r in (ticket.loyalty_redemptions or [])):
        return []
    db.session.flush()
    after = pool_split(ticket)
    changed = []
    for s in _sessions(ticket):
        if s.end_time is None or s.id in skip:
            continue
        if int(before.get(s.id, 0)) == int(after.get(s.id, 0)):
            continue
        r = billing.calculate_charge(s.start_time, s.end_time, s.billing_mode, s.rate_cents,
                                     s.effective_free_seconds(s.end_time))
        was = s.charge_cents
        if paid:
            if was != r['charge_cents']:
                log.error('loyalty: paid ticket %s session %s would change %s -> %s; kept',
                          ticket.id, s.id, was, r['charge_cents'])
            continue
        s.duration_seconds, s.charge_cents = r['duration_seconds'], r['charge_cents']
        if was != s.charge_cents:
            audit_svc.log(user_id, 'POOL_CHARGE_RECALCULATED', 'pool_timer', s.id,
                          before={'charge_cents': was,
                                  'loyalty_free_seconds': int(before.get(s.id, 0))},
                          after={'charge_cents': s.charge_cents,
                                 'loyalty_free_seconds': int(after.get(s.id, 0)),
                                 'reason': 'loyalty'})
        changed.append(s)
    return changed


# ── lifecycle: close, give back ───────────────────────────────────────────────
# The hooks run inside the ticket routes' transaction: they change rows and
# queue calls, never call frequenteasy. Audit rows carry the redemption id.

NOT_USED = 'La recompensa de {nombre} no se usó: se regresó al cliente.'


def _utcnow():
    return datetime.now(timezone.utc)


def _who(red) -> str:
    """Customer name for staff messages (an offline reward has none yet)."""
    return red.customer_name or ('PIN ••••' + str(red.pin or '')[-2:])


def _queue(red, action, now=None):
    row = LoyaltyOutbox(redemption_id=red.id, action=action)
    if now is not None:
        row.next_attempt_at = now
    db.session.add(row)
    return row


def _event(action, red, user_id, **extra):
    audit_svc.log(user_id, action, 'ticket', red.ticket_id, after={
        'redemption_id': red.id, 'status': red.status, 'kind': red.kind,
        'reward_title': red.reward_title, 'customer_name': red.customer_name,
        'discount_cents': int(red.discount_cents or 0),
        'pool_saved_cents': int(red.pool_saved_cents or 0), **extra})


def _give_back(red, reason, user_id, now):
    """LINKED/UNCONFIRMED -> RELEASED. A LINKED reward queues 'liberar'. An
    UNCONFIRMED one was never applied in frequenteasy (still pendiente there),
    so its queued 'confirm' is closed without any call."""
    was, before = red.status, int(red.discount_cents or 0)
    red.status = 'RELEASED'
    red.closed_at = now
    red.discount_cents = 0
    red.target_line_item_id = None
    if was == 'LINKED' and red.canje_id:
        _queue(red, 'release')
    else:
        (LoyaltyOutbox.query
         .filter(LoyaltyOutbox.redemption_id == red.id, LoyaltyOutbox.action == 'confirm',
                 LoyaltyOutbox.done_at.is_(None))
         .update({'done_at': now, 'last_error': f'regresada sin confirmar ({reason})'},
                 synchronize_session=False))
    _event('LOYALTY_RELEASED', red, user_id, reason=reason, previous_status=was,
           previous_discount_cents=before)


def _pool_close(ticket, now):
    """(ids of POOL rewards that saved nothing, {redemption id: cents saved})
    for a closing ticket.

    total(rs) = the ticket's pool charge if only the rewards rs counted
    (pool_allocation over every session, billing.calculate_charge -- the
    function the timer stop uses). A live reward saved nothing when leaving it
    out does not raise total; such rewards are dropped one by one in the order
    they were applied, so giving them back never changes any charge. The
    kept rewards are then added in that order; each one's saving is the drop
    in total it causes, so the savings add up to what the customer saved.
    """
    from app.services import billing
    pools = _counted_pools(ticket)
    live = [r for r in pools if r.status in LIVE]
    if not live:
        return set(), {}
    sessions = _sessions(ticket)
    current = _per_session(pool_allocation(ticket, pools, sessions))
    ends = {s.id: s.end_time or now for s in sessions}
    other = {s.id: s.effective_free_seconds(ends[s.id]) - current[s.id] for s in sessions}

    def total(rs):
        per = _per_session(pool_allocation(ticket, rs, sessions))
        return sum(billing.calculate_charge(s.start_time, ends[s.id], s.billing_mode, s.rate_cents,
                                            max(0, other[s.id] + per[s.id]))['charge_cents']
                   for s in sessions)

    kept, unused = list(pools), set()
    for r in live:
        rest = [x for x in kept if x.id != r.id]
        if total(rest) <= total(kept):
            unused.add(r.id)
            kept = rest
    saved, prev = {}, total([])
    for i, r in enumerate(kept):
        cur = total(kept[:i + 1])
        saved[r.id] = max(0, prev - cur)
        prev = cur
    return unused, saved


def _locked_live(ticket) -> list:
    """The ticket's LINKED/UNCONFIRMED rewards, re-read under FOR UPDATE.

    The collection on the ticket was loaded earlier in the request without a
    lock; a background confirm (_confirmed, which locks the same rows) may
    have committed UNCONFIRMED -> LINKED since. Pending changes are flushed
    first, then the rows are reloaded, so both orders serialize and the hook
    decides on the fresh status and canje_id."""
    if not ticket.loyalty_redemptions:
        return []  # no rewards: no query, no lock
    db.session.flush()
    rows = (TicketLoyaltyRedemption.query.filter_by(ticket_id=ticket.id)
            .with_for_update().populate_existing().all())
    return [r for r in rows if r.status in LIVE]


def on_ticket_closed(ticket, user_id=None) -> list:
    """Paid close (close_ticket, just before its commit). Each LINKED or
    UNCONFIRMED reward that gave something becomes CONSUMED (a LINKED one
    queues 'consumir'; an UNCONFIRMED one is consumed by its queued 'confirm');
    one that gave nothing is given back. Returns the Spanish warnings for the
    close screen. Never calls frequenteasy; never changes the ticket total."""
    reds = _locked_live(ticket)
    if not reds:
        return []
    user_id = user_id or ticket.closed_by
    now = _utcnow()
    split = pool_split(ticket)
    unused, saved = _pool_close(ticket, now)
    warnings = []
    for r in sorted(reds, key=_sort_key):
        if r.kind == 'POOL':
            used = r.id not in unused
            r.pool_saved_cents = int(saved.get(r.id, 0)) if used else 0
        elif r.kind == 'PRODUCT':
            used = r.target_line_item_id is not None and int(r.discount_cents or 0) > 0
        else:
            used = int(r.discount_cents or 0) > 0
        if used:
            was = r.status
            r.status = 'CONSUMED'
            r.closed_at = now
            if was == 'LINKED':
                _queue(r, 'consume')
            _event('LOYALTY_CONSUMED', r, user_id, previous_status=was)
        else:
            _give_back(r, 'close-unused', user_id, now)
            warnings.append(NOT_USED.format(nombre=_who(r)))
    db.session.flush()
    # The bill is paid: a POOL reward is given back here only when leaving it
    # out changes no charge (_pool_close), so no stored charge moves; paid=True
    # only checks that (and logs if not), it never rewrites a paid amount.
    resync_pool_charges(ticket, split, user_id, paid=True)
    return warnings


def on_ticket_dropped(ticket, reason: str, user_id=None) -> None:
    """Cancel, force-close, clean-ghosts, or a void-timer that closes the
    ticket: none is a paid bill, so every live reward goes back."""
    reds = _locked_live(ticket)
    if not reds:
        return
    user_id = user_id or ticket.closed_by
    now = _utcnow()
    split = pool_split(ticket)
    for r in sorted(reds, key=_sort_key):
        _give_back(r, reason, user_id, now)
    db.session.flush()
    # A POOL reward's minutes leave the stored charge of the sessions that
    # had stopped; the totals follow (the void-timer close computed them
    # before this hook).
    if resync_pool_charges(ticket, split, user_id):
        ticket.recalculate_totals()


def release_redemption(redemption, user_id) -> None:
    """A manager removes the reward line from an open ticket. Caller commits."""
    from app.models.ticket import Ticket
    _require_manager(user_id)
    if redemption is None or redemption.status not in LIVE:
        raise LoyaltyRefusal('NO_EDITABLE')
    ticket = db.session.get(Ticket, redemption.ticket_id)
    if ticket is None or ticket.status != 'OPEN':
        raise LoyaltyRefusal('TICKET_NOT_OPEN')
    split = pool_split(ticket)
    _give_back(redemption, 'manual', user_id, _utcnow())
    db.session.flush()
    resync_pool_charges(ticket, split, user_id)
    ticket.recalculate_totals()
    ticket.version = (ticket.version or 0) + 1


# ── outbox: the background sender ─────────────────────────────────────────────
# One row = one call. Each row is leased (next_attempt_at pushed ahead) and
# committed before any HTTP, so no row lock is held while frequenteasy answers
# and a crash only delays the row. Every outcome is committed per row.

RETRY_CAP_MINUTES = 60
LEASE = timedelta(minutes=10)


def retry_minutes(attempts: int) -> int:
    """Wait before the next try after `attempts` failures: 2, 4, 8 ... 60 min."""
    return min(2 ** min(max(int(attempts), 0), 6), RETRY_CAP_MINUTES)


def _retry_reason(e):
    """last_error for a frequenteasy refusal that is retried like an outage,
    or None when the refusal is final. A rejected key (401/403) is retried:
    once the owner fixes the key, the queue drains by itself."""
    if e.status in (401, 403):
        return 'LLAVE_RECHAZADA'
    if e.status == 429 or e.code == 'DEMASIADOS_INTENTOS':
        return str(e)
    return None


def review_items() -> list:
    """Cases for the owner's "Recompensas por revisar" list: rewards under
    REVIEW, plus given-back rewards whose 'liberar' frequenteasy refused
    (they stay RELEASED so nothing is discounted again)."""
    return (TicketLoyaltyRedemption.query
            .filter(db.or_(TicketLoyaltyRedemption.status == 'REVIEW',
                           db.and_(TicketLoyaltyRedemption.status == 'RELEASED',
                                   TicketLoyaltyRedemption.review_reason.isnot(None))))
            .order_by(TicketLoyaltyRedemption.created_at, TicketLoyaltyRedemption.id)
            .all())


def process_outbox(now=None, limit=50) -> dict:
    """Send due outbox rows. Never raises. Does nothing while loyalty is off."""
    stats = {'sent': 0, 'retry': 0, 'review': 0, 'skipped': 0, 'error': 0}
    try:
        if not is_enabled():
            db.session.rollback()
            stats['disabled'] = True
            return stats
        try:
            client = loyalty_client.client_from_settings()
        except loyalty_client.FrequenteasyError:
            db.session.rollback()
            stats['not_configured'] = True
            return stats
        now = now or _utcnow()
        ids = [i for (i,) in db.session.query(LoyaltyOutbox.id)
               .filter(LoyaltyOutbox.done_at.is_(None), LoyaltyOutbox.next_attempt_at <= now)
               .order_by(LoyaltyOutbox.next_attempt_at, LoyaltyOutbox.id)
               .limit(limit).all()]
        db.session.rollback()
        for row_id in ids:
            outcome = _run_row(client, row_id, now)
            stats[outcome] += 1
            if outcome == 'retry':
                break  # frequenteasy is not answering: the rest wait for the next run
    except Exception:  # noqa: BLE001 -- the scheduler must keep running
        db.session.rollback()
        log.exception('loyalty outbox run failed')
        stats['error'] += 1
    return stats


def _run_row(client, row_id, now) -> str:
    try:
        return _send(client, row_id, now)
    except Exception as e:  # noqa: BLE001
        db.session.rollback()
        log.exception('loyalty outbox row %s failed', row_id)
        try:
            row = db.session.get(LoyaltyOutbox, row_id)
            if row is not None and row.done_at is None:
                _defer(row, now, f'error interno: {type(e).__name__}')
            db.session.commit()
        except Exception:  # noqa: BLE001
            db.session.rollback()
            log.exception('loyalty outbox row %s: could not record the failure', row_id)
        return 'error'


def _claim(row_id, now) -> bool:
    got = db.session.execute(text(
        "UPDATE loyalty_outbox SET next_attempt_at = :lease"
        " WHERE id = :id AND done_at IS NULL AND next_attempt_at <= :now RETURNING id"),
        {'id': row_id, 'now': now, 'lease': now + LEASE}).first()
    db.session.commit()
    return got is not None


def _defer(row, now, message):
    row.attempts = int(row.attempts or 0) + 1
    row.next_attempt_at = now + timedelta(minutes=retry_minutes(row.attempts))
    row.last_error = str(message)[:500]


def _retry(row_id, now, message) -> str:
    _defer(db.session.get(LoyaltyOutbox, row_id), now, message)
    db.session.commit()
    return 'retry'


def _finish(row_id, now, note=None, outcome='sent') -> str:
    row = db.session.get(LoyaltyOutbox, row_id)
    row.done_at = now
    row.last_error = note
    db.session.commit()
    return outcome


def _review(row_id, now, code, message) -> str:
    """frequenteasy refused: the row is done and the owner reviews the case."""
    row = db.session.get(LoyaltyOutbox, row_id)
    red = (TicketLoyaltyRedemption.query.filter_by(id=row.redemption_id)
           .with_for_update().populate_existing().one())
    row.done_at = now
    row.last_error = f'{code}: {message}'[:500]
    if row.action == 'confirm' and red.status == 'RELEASED':
        db.session.commit()  # given back meanwhile: frequenteasy never applied it
        return 'skipped'
    was = red.status
    reason = f'{code}: {message}'[:1000]
    if was != 'REVIEW':
        try:
            with db.session.begin_nested():
                red.status = 'REVIEW'
                red.review_reason = reason
                db.session.flush()
        except IntegrityError:
            # Another active row holds this canje: keep the status, keep the reason.
            red.review_reason = reason
        _event('LOYALTY_REVIEW', red, None, code=code, message=message, outbox_action=row.action,
               previous_status=was)
    db.session.commit()
    return 'review'


def _send(client, row_id, now) -> str:
    if not _claim(row_id, now):
        return 'skipped'
    row = db.session.get(LoyaltyOutbox, row_id)
    if row.action == 'confirm':
        return _confirm(client, row_id, now)
    red = db.session.get(TicketLoyaltyRedemption, row.redemption_id)
    action, canje_id = row.action, red.canje_id
    db.session.rollback()  # no transaction open while frequenteasy answers
    if not canje_id:
        return _finish(row_id, now, 'sin canje de frequenteasy', 'skipped')
    try:
        if action == 'consume':
            client.consume(canje_id)
        else:
            client.release(canje_id)
    except loyalty_client.FrequenteasyDown as e:
        return _retry(row_id, now, e)
    except loyalty_client.FrequenteasyError as e:
        retry = _retry_reason(e)
        if retry:
            return _retry(row_id, now, retry)
        if action == 'release':
            return _release_refused(row_id, now, e.code, e.message)
        return _review(row_id, now, e.code, e.message)
    return _finish(row_id, now)


def _release_refused(row_id, now, code, message) -> str:
    """frequenteasy refused 'liberar'. The reward stays RELEASED (never
    REVIEW, which would count its discount or free minutes again); the
    reason puts it on the owner's review list (review_items)."""
    row = db.session.get(LoyaltyOutbox, row_id)
    red = (TicketLoyaltyRedemption.query.filter_by(id=row.redemption_id)
           .with_for_update().populate_existing().one())
    if red.status != 'RELEASED':
        db.session.rollback()
        return _review(row_id, now, code, message)
    row.done_at = now
    row.last_error = f'{code}: {message}'[:500]
    red.review_reason = f'{code}: {message}'[:1000]
    _event('LOYALTY_REVIEW', red, None, code=code, message=message, outbox_action='release',
           previous_status='RELEASED')
    db.session.commit()
    return 'review'


def _confirm(client, row_id, now) -> str:
    """An offline reward: look the PIN up, check it is the same reward,
    aplicar (ref = ticket id), then consumir if the ticket already closed."""
    row = db.session.get(LoyaltyOutbox, row_id)
    red = db.session.get(TicketLoyaltyRedemption, row.redemption_id)
    if red.status not in ('UNCONFIRMED', 'CONSUMED') or red.canje_id:
        return _finish(row_id, now, f'nada que confirmar ({red.status})', 'skipped')
    pin, reward_id, ref = red.pin, str(red.reward_id or ''), str(red.ticket_id)
    db.session.rollback()
    try:
        canje = client.lookup(pin)
    except loyalty_client.FrequenteasyDown as e:
        return _retry(row_id, now, e)
    except loyalty_client.FrequenteasyError as e:
        retry = _retry_reason(e)
        if retry:
            return _retry(row_id, now, retry)
        code = 'PIN_NO_ENCONTRADO' if e.status == 404 else e.code
        return _review(row_id, now, code, e.message or MESSAGES.get(code, code))
    if not isinstance(canje, dict) or not canje.get('id'):
        return _retry(row_id, now, 'respuesta inválida de frequenteasy')
    canje_id = str(canje['id'])
    rec = canje.get('recompensa') if isinstance(canje.get('recompensa'), dict) else {}
    if str(rec.get('id') or '') != reward_id:
        return _review(row_id, now, 'RECOMPENSA_DISTINTA',
                       f'En frequenteasy ese PIN es de otra recompensa: {rec.get("titulo") or rec.get("id")}.')
    estado = str(canje.get('estado') or '').lower()
    ours = str(canje.get('referenciaExterna') or '') == ref
    consumed_there = False
    if estado == 'pendiente':
        try:
            client.apply(canje_id, ref)
        except loyalty_client.FrequenteasyDown as e:
            return _retry(row_id, now, e)
        except loyalty_client.FrequenteasyError as e:
            retry = _retry_reason(e)
            if retry:
                return _retry(row_id, now, retry)
            return _review(row_id, now, e.code, e.message or MESSAGES.get(e.code, e.code))
    elif estado in ('aplicado', 'consumido') and ours:
        consumed_there = estado == 'consumido'  # a retry after a crash
    elif estado == 'aplicado':
        return _review(row_id, now, 'YA_APLICADO', MESSAGES['YA_APLICADO'])
    else:
        return _review(row_id, now, 'NO_PENDIENTE', f'El canje está "{estado}" en frequenteasy.')
    return _confirmed(client, row_id, canje_id, consumed_there, now)


def _confirmed(client, row_id, canje_id, consumed_there, now) -> str:
    row = db.session.get(LoyaltyOutbox, row_id)
    red = (TicketLoyaltyRedemption.query.filter_by(id=row.redemption_id)
           .with_for_update().populate_existing().one())
    try:
        with db.session.begin_nested():
            red.canje_id = canje_id
            db.session.flush()
    except IntegrityError:
        return _review(row_id, now, 'YA_APLICADO', 'Ese canje ya está en otra cuenta del POS.')
    was = red.status
    row.done_at = now
    row.last_error = None
    follow = None
    if was == 'UNCONFIRMED':
        red.status = 'LINKED'
    elif was == 'CONSUMED' and not consumed_there:
        follow = _queue(red, 'consume', now)        # the ticket already closed
    elif was == 'RELEASED':
        follow = _queue(red, 'release', now)        # given back while confirming
    _event('LOYALTY_CONFIRMED', red, None, canje_id=canje_id, previous_status=was)
    db.session.flush()
    follow_id = follow.id if follow is not None else None
    db.session.commit()
    if follow_id is not None:
        _run_row(client, follow_id, now)
    return 'sent'


# ── serialization ─────────────────────────────────────────────────────────────

def eligible_line_ids(r) -> list:
    """Live lines of the ticket a LINKED/UNCONFIRMED PRODUCT reward could target:
    same rule as refresh_discounts (item list or category, unit worth > 0)."""
    if r.kind != 'PRODUCT' or r.status not in LIVE:
        return []
    from app.models.ticket import Ticket
    ticket = db.session.get(Ticket, r.ticket_id)
    if ticket is None:
        return []
    lines = _ticket_lines(ticket)
    promo_by_line, _ = _line_promos(ticket, {x.id for x in lines})
    unit_value = _unit_values(lines, promo_by_line)
    return [x.id for x in lines if _eligible(r, x) and unit_value.get(x.id, 0) > 0]


def print_lines(ticket) -> list:
    """Receipt lines for the rewards whose discount counts, in the shape the
    print agent reads from applied_promotions ({name, discount_cents}). Only
    the print payload carries them: the ticket screen shows the reward lines."""
    out = []
    for r in sorted(ticket.loyalty_redemptions or [], key=_sort_key):
        cents = int(r.discount_cents or 0)
        if r.status not in COUNTED or cents <= 0:
            continue
        who = (r.customer_name or '').strip()
        title = (r.reward_title or '').strip()
        name = 'Recompensa: ' + (f'{who} · {title}' if who else title)
        out.append({'promotion_id': None, 'name': name, 'promo_type': 'LOYALTY',
                    'discount_cents': cents})
    return out


def redemption_dict(r) -> dict:
    """What the ticket payload shows. Never the full PIN, never the key."""
    pin = str(r.pin or '')
    return {
        'id': r.id,
        'reward_id': r.reward_id,
        'reward_title': r.reward_title,
        'customer_name': r.customer_name,
        'kind': r.kind,
        'summary': summary(r),
        'status': r.status,
        'discount_cents': int(r.discount_cents or 0),
        'free_minutes': r.free_minutes,
        'pool_saved_cents': int(r.pool_saved_cents or 0),
        'target_line_item_id': r.target_line_item_id,
        'eligible_line_ids': eligible_line_ids(r),
        'waiting_for_item': (r.kind == 'PRODUCT' and r.status in LIVE
                             and r.target_line_item_id is None),
        'products': _product_label(r) if r.kind == 'PRODUCT' else None,
        'pin_hint': '••••' + pin[-2:] if pin else None,
        'created_by': r.created_by,
        'created_at': r.created_at.isoformat() if r.created_at else None,
    }


# --- Reports ---------------------------------------------------------------

def loyalty_given(f, t) -> dict:
    """What loyalty rewards gave away on tickets CLOSED between f and t (UTC).

    cents   = discount_cents + pool_saved_cents of the redemptions
    tickets = how many closed tickets carry one

    CONSUMED counts: the customer got it and frequenteasy was told. REVIEW
    counts too: a REVIEW redemption on a closed ticket keeps its discount in
    the bill (only the call to frequenteasy needs a human), so leaving it out
    would make the report disagree with the money taken. RELEASED never counts
    (the reward went back to the customer), and neither do open or void
    tickets (the bill is not final).
    """
    row = db.session.execute(text("""
        SELECT COALESCE(SUM(r.discount_cents + r.pool_saved_cents), 0) AS cents,
               COUNT(DISTINCT r.ticket_id)                              AS tickets
        FROM ticket_loyalty_redemptions r
        JOIN tickets tk ON tk.id = r.ticket_id
        WHERE tk.status = 'CLOSED'
          AND tk.closed_at BETWEEN :f AND :t
          AND r.status IN ('CONSUMED', 'REVIEW')
    """), {'f': f, 't': t}).mappings().one()
    return {'cents': int(row['cents'] or 0), 'tickets': int(row['tickets'] or 0)}
