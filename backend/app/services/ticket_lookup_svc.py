"""Receipt code lookup and the rule for who may edit a closed ticket's payment.

The receipt code is the last 6 characters of the ticket UUID, uppercase. A
MANAGER may edit the payment of a CLOSED ticket only while its money still
belongs to the open cash register; once that register is closed, only the
owner (ADMIN) may. The decision uses the JWT role, never whose PIN was typed.
"""
import re

from sqlalchemy import func

from app.models.cash_session import CashSession
from app.models.ticket import Ticket

_UNSET = object()
_CODE_RE = re.compile(r'[0-9A-F]{6}')


def receipt_code(ticket_id: str) -> str:
    return ticket_id[-6:].upper()


def normalize_code(raw):
    """Strip '#' and spaces, uppercase. None unless exactly 6 chars of 0-9A-F."""
    if not isinstance(raw, str):
        return None
    code = raw.replace('#', '').replace(' ', '').upper()
    return code if _CODE_RE.fullmatch(code) else None


def current_session():
    return (CashSession.query.filter_by(status='OPEN')
            .order_by(CashSession.opened_at.desc()).first())


def current_session_locked():
    """Same as current_session(), but takes a shared row lock (FOR SHARE) and
    reloads the row. close_session locks the register row FOR UPDATE, so while
    we hold this lock the register cannot be closed under us."""
    return (CashSession.query.filter_by(status='OPEN')
            .order_by(CashSession.opened_at.desc())
            .with_for_update(read=True).populate_existing().first())


def in_current_session(ticket, session=_UNSET) -> bool:
    """Same rule as the cash summary: an OPEN register and opened at or after it."""
    if session is _UNSET:
        session = current_session()
    if session is None or ticket.opened_at is None or session.opened_at is None:
        return False
    return ticket.opened_at >= session.opened_at


def can_edit_payment(ticket, role, session=_UNSET) -> bool:
    if ticket.status != 'CLOSED':
        return False
    if role == 'ADMIN':
        return True
    if role == 'MANAGER':
        return in_current_session(ticket, session)
    return False


def find_by_code(code: str, limit: int = 20):
    return (Ticket.query
            .filter(func.upper(func.right(Ticket.id, 6)) == code)
            .order_by(Ticket.opened_at.desc())
            .limit(limit).all())
