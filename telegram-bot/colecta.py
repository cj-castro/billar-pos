"""Rules for registering a safe pickup (colecta) from Telegram.

No Telegram import here, so backend/tests/test_telegram_colecta.py can test it.
Spec: docs/superpowers/specs/2026-12-12-telegram-colecta-design.md
"""
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

MAX_BACK = timedelta(days=7)
CONFIRM_TTL = timedelta(minutes=10)
MAX_CENTS = 2147483647          # safe_collections.amount_cents is a 32-bit integer

USAGE = ('Uso: /colecta <monto> [cuándo] [nota]\n'
         'Cuándo: 23:00 · ayer 23:00 · 05/12 23:00 (sin cuándo: ahora)')

_AMOUNT = re.compile(r'\$?(\d{1,3}(,\d{3})+|\d+)(\.\d{1,2})?')
_CLOCK = re.compile(r'(\d{1,2}):(\d{2})')
_DATE = re.compile(r'(\d{1,2})/(\d{1,2})')


class ColectaError(Exception):
    """str(e) is the message shown to the person."""


@dataclass(frozen=True)
class Pickup:
    amount_cents: int
    collected_at: datetime
    note: str | None
    back_dated: bool            # True when the person typed a time
    sent_at: datetime


def parse_users(raw):
    """COLECTA_USERS '<telegram_id>:<pos_username>,...' -> (users, bad entries)."""
    users, bad = {}, []
    for entry in (raw or '').split(','):
        entry = entry.strip()
        if not entry:
            continue
        ident, sep, name = entry.partition(':')
        ident, name = ident.strip(), name.strip()
        if sep and ident.isdecimal() and name:
            users[int(ident)] = name
        else:
            bad.append(entry)
    return users, bad


def parse_amount_cents(value):
    if not _AMOUNT.fullmatch(value):
        raise ColectaError(f'Monto inválido: {value!r}. Ejemplo: 1500 o 1,500.50')
    cents = int(Decimal(value.lstrip('$').replace(',', '')) * 100)
    if not 0 < cents <= MAX_CENTS:
        raise ColectaError('El monto debe ser mayor que cero y razonable.')
    return cents


def _clock(word):
    match = _CLOCK.fullmatch(word)
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ColectaError('Falta la hora o no es válida. Usa HH:MM, por ejemplo 23:00.')
    return int(match[1]), int(match[2])


def _on_day(year, month, day, clock, tz):
    try:
        return datetime(year, month, day, clock[0], clock[1], tzinfo=tz)
    except ValueError:
        raise ColectaError('Esa fecha no existe.') from None


def _parse_when(words, now, tz):
    """Read the leading words as a time -> (datetime or None, words used)."""
    if not words:
        return None, 0
    first = words[0].lower()
    second = words[1] if len(words) > 1 else ''
    if first == 'ayer':
        day = now - timedelta(days=1)
        return _on_day(day.year, day.month, day.day, _clock(second), tz), 2
    if _DATE.match(first):
        match = _DATE.fullmatch(first)
        if not match:
            raise ColectaError('Fecha inválida. Usa DD/MM, por ejemplo 05/12 23:00.')
        day, month, clock = int(match[1]), int(match[2]), _clock(second)
        when = _on_day(now.year, month, day, clock, tz)
        if when > now:
            # "31/12" sent in January means last year.
            last_year = _on_day(now.year - 1, month, day, clock, tz)
            if now - last_year <= MAX_BACK:
                when = last_year
        return when, 2
    if re.match(r'\d{1,2}:', first):
        return _on_day(now.year, now.month, now.day, _clock(first), tz), 1
    return None, 0


def parse_command(args, sent_at, tz):
    """The words after /colecta -> Pickup. sent_at is when Telegram got the message."""
    if not args:
        raise ColectaError(USAGE)
    cents = parse_amount_cents(args[0])
    now = sent_at.astimezone(tz)
    when, used = _parse_when(args[1:], now, tz)
    if when and when > now:
        raise ColectaError('Esa hora está en el futuro. Si fue anoche, escribe "ayer" antes de la hora.')
    if when and now - when > MAX_BACK:
        raise ColectaError('Solo se puede registrar hasta 7 días atrás.')
    note = ' '.join(args[1 + used:]).strip() or None
    return Pickup(cents, when or now, note, when is not None, now)


def may_run(command, user_id, chat_id, admin_chat_id, users):
    if command == 'miid':
        return True
    if command == 'colecta':
        return user_id in users and chat_id == user_id      # private chat only
    return user_id in users or str(admin_chat_id) in (str(user_id), str(chat_id))


def recipients(users, admin_chat_id, actor_id):
    """Who hears about a new pickup: everyone listed and the admin chat, not the actor."""
    ids = list(users)
    try:
        ids.append(int(admin_chat_id))
    except (TypeError, ValueError):
        pass
    return [i for i in dict.fromkeys(ids) if i != actor_id]


def build_notes(pickup, tz):
    tag = 'Telegram'
    if pickup.back_dated:
        tag += f', registrada {pickup.sent_at.astimezone(tz):%d/%m %H:%M}'
    return f'{pickup.note} ({tag})' if pickup.note else f'({tag})'


def format_money(cents):
    pesos, rest = divmod(cents, 100)
    return f'${pesos:,}.{rest:02d}'


class PendingStore:
    """Questions waiting for Confirmar. In memory: a restart drops them."""

    def __init__(self):
        self._items = {}

    def add(self, user_id, pickup, now):
        self._items = {k: v for k, v in self._items.items() if v[2] > now}
        token = secrets.token_hex(8)
        self._items[token] = (user_id, pickup, now + CONFIRM_TTL)
        return token

    def take(self, token, user_id, now):
        """Remove and return the pickup, so one question saves at most once."""
        item = self._items.get(token)
        if not item or item[2] <= now:
            self._items.pop(token, None)
            raise ColectaError('Esa confirmación ya no está disponible. Revisa la página de '
                               'Colectas antes de enviar /colecta otra vez.')
        if item[0] != user_id:
            raise ColectaError('Solo quien envió la colecta puede confirmarla.')
        del self._items[token]
        return item[1]


# ---------- database ----------

def admin_name(engine, username):
    """Name of the active ADMIN with this POS username, or None."""
    with engine.connect() as conn:
        return conn.execute(text(
            "SELECT name FROM users WHERE username = :u AND role = 'ADMIN' AND is_active"),
            {'u': username}).scalar()


def save_pickup(engine, pickup, username, tz):
    """Insert the pickup -> (row id, admin name).

    One statement checks the admin and inserts, so a user demoted a moment
    ago cannot slip in between.
    """
    with engine.begin() as conn:
        row = conn.execute(text("""
            WITH who AS (
                SELECT id, name FROM users
                 WHERE username = :u AND role = 'ADMIN' AND is_active
            ), saved AS (
                INSERT INTO safe_collections (amount_cents, collected_by, notes, created_at)
                SELECT :amount, id, :notes, :created_at FROM who
                RETURNING id
            )
            SELECT saved.id, who.name FROM saved, who
        """), {'u': username, 'amount': pickup.amount_cents,
               'notes': build_notes(pickup, tz), 'created_at': pickup.collected_at}).first()
    if not row:
        raise ColectaError('Tu usuario del POS no es un administrador activo. No se guardó nada.')
    return row[0], row[1]
