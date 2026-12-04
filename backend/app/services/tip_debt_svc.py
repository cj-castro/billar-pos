"""Pending tips ("propinas pendientes", migration 062).

Bar policy: every tip, card tips too, is paid in cash from the drawer at the
close. When the drawer cannot cover them, the unpaid part is a debt to staff.
The debt is a ledger (tip_debt_moves) split floor / bar / kitchen; the balance
of an area is the sum of its moves (+ owed, - paid).

Paying order at a close: the pending tips first (oldest debt), then that
night's tips. Pending tips paid at a close come out of each area in proportion
to that area's pending balance, so a change of the tip percentages never
changes the split of old debt. That night's unpaid tips are split with the
percentages in force at the close.

The owner can also pay pending tips between closes: with money from outside
the drawer (PAID_BY_OWNER, no session) or with cash taken from the open
register (PAID_FROM_DRAWER, session_id = that register). A drawer payment
leaves the register, so that register's expected cash subtracts it (see
drawer_paid_cents); its close then pays only the debt that is left.

Money is integer cents everywhere.
"""
from sqlalchemy import func, or_, text

from app.extensions import db
from app.models.cash_session import TipDebtMove, TipDistributionConfig

OWED_AT_CLOSE = 'OWED_AT_CLOSE'
PAID_AT_CLOSE = 'PAID_AT_CLOSE'
PAID_BY_OWNER = 'PAID_BY_OWNER'
PAID_FROM_DRAWER = 'PAID_FROM_DRAWER'
DEFAULT_PCT = (30, 40, 30)


def split(amount: int, pct: tuple) -> tuple:
    """amount -> (floor, bar, kitchen) by percentages. Floor and bar are
    rounded down, kitchen gets the remainder: the three always add up to
    amount."""
    floor_pct, bar_pct, _ = pct
    floor = amount * floor_pct // 100
    bar = amount * bar_pct // 100
    return floor, bar, amount - floor - bar


def split_by_balance(amount: int, balances: tuple) -> tuple:
    """amount -> (floor, bar, kitchen) in proportion to each area's balance.

    Each share is rounded down; the cents left over go to the area with the
    largest balance (then the next largest, and so on), never more than an
    area holds. Raises ValueError when amount is negative or above the total
    balance."""
    bal = tuple(max(0, int(b)) for b in balances)
    total = sum(bal)
    if amount < 0 or amount > total:
        raise ValueError(f'amount {amount} outside 0..{total}')
    if amount == 0:
        return 0, 0, 0
    parts = [amount * b // total for b in bal]
    rest = amount - sum(parts)
    # Largest balance first; ties keep the order floor, bar, kitchen.
    for i in sorted(range(3), key=lambda i: -bal[i]):
        if rest == 0:
            break
        take = min(rest, bal[i] - parts[i])
        parts[i] += take
        rest -= take
    return tuple(parts)


def balances() -> tuple:
    """(floor, bar, kitchen): the pending balance of each area now."""
    row = db.session.query(
        func.coalesce(func.sum(TipDebtMove.floor_cents), 0),
        func.coalesce(func.sum(TipDebtMove.bar_cents), 0),
        func.coalesce(func.sum(TipDebtMove.kitchen_cents), 0),
    ).one()
    return tuple(int(v) for v in row)


def balances_before_close(session) -> tuple:
    """(floor, bar, kitchen) of the debt a closed session carried in to its
    close: every move written before its close, except the moves of the
    close itself (OWED_AT_CLOSE, PAID_AT_CLOSE). The register's own
    PAID_FROM_DRAWER moves count: they were paid before the close, so the
    close found the smaller balance (adds up to tips_pending_in_cents).
    Display only (the close screen's split of pending_in)."""
    if session.closed_at is None:
        return balances()
    row = db.session.query(
        func.coalesce(func.sum(TipDebtMove.floor_cents), 0),
        func.coalesce(func.sum(TipDebtMove.bar_cents), 0),
        func.coalesce(func.sum(TipDebtMove.kitchen_cents), 0),
    ).filter(
        TipDebtMove.created_at <= session.closed_at,
        or_(TipDebtMove.session_id.is_(None), TipDebtMove.session_id != session.id,
            TipDebtMove.kind == PAID_FROM_DRAWER),
    ).one()
    return tuple(int(v) for v in row)


def drawer_paid_cents(session_id) -> int:
    """Pending tips the owner paid with cash from this register (its
    PAID_FROM_DRAWER moves), as a positive amount. Expected cash subtracts it,
    open or closed. The analytics view v_bola8_flujo_caja subtracts the same."""
    total = db.session.query(func.coalesce(func.sum(TipDebtMove.amount_cents), 0)).filter(
        TipDebtMove.session_id == session_id, TipDebtMove.kind == PAID_FROM_DRAWER).scalar()
    return -int(total)


def session_moves(session_id) -> dict:
    """{kind: (floor, bar, kitchen)}: the moves of a session, summed by kind
    (a close's OWED_AT_CLOSE / PAID_AT_CLOSE, and PAID_FROM_DRAWER payments)."""
    rows = db.session.query(
        TipDebtMove.kind,
        func.coalesce(func.sum(TipDebtMove.floor_cents), 0),
        func.coalesce(func.sum(TipDebtMove.bar_cents), 0),
        func.coalesce(func.sum(TipDebtMove.kitchen_cents), 0),
    ).filter(TipDebtMove.session_id == session_id).group_by(TipDebtMove.kind).all()
    return {r[0]: (int(r[1]), int(r[2]), int(r[3])) for r in rows}


def area_slip(session, tonight_tips: int, pct: tuple, debt_in: tuple):
    """(pay, pending) per area (floor, bar, kitchen) for the tip slip, or
    (None, None) for a close made before 062 (the caller keeps the old split).

    Open session: pay = what each area is to be paid at the close: its share
    of tonight's tips plus its pending balance (debt_in); pending is None.
    The three add up to tip_payout_cents.

    Closed session: pay = what each area was paid: its share of tonight's
    tips, less tonight's part it was not paid (this close's OWED_AT_CLOSE),
    plus the pending tips this close paid it (its PAID_AT_CLOSE). The three
    add up to tips_paid_cents. pending = what each area is still owed right
    after this close: its balance before the close plus this close's moves
    (adds up to tips_pending_after_cents). Later payments do not change it,
    so a reprint shows what the slip said that night. The slip covers the
    close only: a PAID_FROM_DRAWER payment earlier that night is its own
    line on the corte, not on the slip (it is left out of pay, and it is
    already inside the balance before the close)."""
    if session.status == 'OPEN':
        share = split(tonight_tips, pct)
        return tuple(a + b for a, b in zip(share, debt_in)), None
    if session.tips_paid_cents is None:
        return None, None
    mv = session_moves(session.id)
    owed = mv.get(OWED_AT_CLOSE, (0, 0, 0))
    paid_pending = tuple(-x for x in mv.get(PAID_AT_CLOSE, (0, 0, 0)))
    tonight_paid = _tonight_paid(tonight_tips, owed, session.tips_paid_cents - sum(paid_pending), pct)
    pay = tuple(a + b for a, b in zip(tonight_paid, paid_pending))
    before = balances_before_close(session)
    pending = tuple(b + o - p for b, o, p in zip(before, owed, paid_pending))
    return pay, pending


def _tonight_paid(tonight_tips: int, owed: tuple, tonight_paid_total: int, pct: tuple) -> tuple:
    """(floor, bar, kitchen) of tonight's tips paid at a close: each area's
    share of tonight's tips less its part of the unpaid tips (owed). When
    that does not add up to tonight_paid_total or goes negative (the
    percentages or a tip changed after the close, or a cent of rounding),
    split what was paid of tonight's tips instead, so the areas still add up
    to the tips paid and none is negative. Shared by the slip of a closed
    session (area_slip) and the dry run of a close (allocate)."""
    paid = tuple(a - b for a, b in zip(split(tonight_tips, pct), owed))
    if min(paid) < 0 or sum(paid) != tonight_paid_total:
        paid = split(max(0, tonight_paid_total), pct)
    return paid


def allocate(tonight_tips: int, paid: int, bal: tuple, pct: tuple) -> dict:
    """Dry run of a close that pays `paid` (0..due) of the tips. Pure: no
    database. record_close writes exactly these moves, and the open
    register's projection (tip_distribution_projected) shows exactly these
    per-area amounts, so the preview and the close cannot disagree.

    Paying order: the pending tips first, split by each area's balance
    (bal), then tonight's tips; tonight's unpaid tips are split by pct.
    Returns (each a (floor, bar, kitchen) tuple, positive amounts):
      paid_pending: pending tips paid (record_close: PAID_AT_CLOSE, negated)
      owed_tonight: tonight's tips not paid (record_close: OWED_AT_CLOSE)
      pay:          what each area is paid (adds up to paid)
      pending:      what each area is still owed after it (adds up to due - paid)
    """
    pending_in = sum(bal)
    paid_pending_total = min(paid, pending_in)
    owed_tonight_total = tonight_tips - (paid - paid_pending_total)
    paid_pending = split_by_balance(paid_pending_total, bal) if paid_pending_total > 0 else (0, 0, 0)
    owed_tonight = split(owed_tonight_total, pct) if owed_tonight_total > 0 else (0, 0, 0)
    tonight_paid = _tonight_paid(tonight_tips, owed_tonight, paid - paid_pending_total, pct)
    return {
        'paid_pending': paid_pending,
        'owed_tonight': owed_tonight,
        'pay': tuple(a + b for a, b in zip(paid_pending, tonight_paid)),
        'pending': tuple(b - p + o for b, p, o in zip(bal, paid_pending, owed_tonight)),
    }


def projected_paid(due: int, cash_before_tips: int, smallest_coin: int = 1) -> tuple:
    """(paid, pending): the tips an OPEN register's close would pay, and what
    would stay as debt. The close pays what the drawer holds, never more than
    is due: paid = min(due, max(0, cash_before_tips)), where cash_before_tips
    is what the drawer should hold before paying tips (expected cash without
    the tips term). The centavos rule, as record_close applies it: unpaid
    tips below the smallest coin are not a debt, so the close counts them as
    paid (paid = due, pending 0). Pure. The analytics view v_bola8_flujo_caja
    uses the same rule for an open register."""
    paid = min(due, max(0, cash_before_tips))
    if due - paid < smallest_coin:
        paid = due
    return paid, due - paid


def lock_ledger():
    """Serialize writers of the ledger until the end of this transaction.
    Every code path that reads the balance and then writes a move must call
    this first, so two of them (a close and an owner payment) cannot both
    spend the same balance. Plain readers are not blocked."""
    db.session.execute(text('LOCK TABLE tip_debt_moves IN SHARE ROW EXCLUSIVE MODE'))


def current_pct() -> tuple:
    """The tip distribution percentages in force now (row 1)."""
    cfg = db.session.get(TipDistributionConfig, 1)
    if cfg is None:
        return DEFAULT_PCT
    return (cfg.floor_pct, cfg.bar_pct, cfg.kitchen_pct)


def smallest_coin_cents() -> int:
    """The smallest denomination of the venue currency (MXN: 50 cents); 1
    cent for a currency with no denomination table."""
    from app.services import cash_count_svc, cash_handoff_svc
    table = cash_count_svc.denominations(cash_handoff_svc.currency())
    return min((d['cents'] for d in table), default=1)


def paid_error(paid, due: int, after_lines: dict, currency: str):
    """Check the tips paid of a count close. Returns None when the close may
    go on, else an error code:

    - 'VALIDATION': paid is not an int (or is a bool) or is negative.
    - 'TIPS_CHANGED': paid is more than due (the tips changed while the
      manager was closing, e.g. in a confirm dialog).
    - 'TIPS_UNPAID_WITH_CASH': tips are left unpaid although a bill or coin
      still in the drawer could pay part of them.

    after_lines is the count AFTER paying tips ({denomination key: qty}).
    Unpaid tips below the smallest coin are not a debt (the centavos rule).
    Otherwise the unpaid tips may stay as a debt only when every piece left
    in the drawer is bigger than the unpaid amount: the manager cannot make
    change (tips 150 with two 100 bills pays 100, the other 100 stays). This
    is the same rule as the close screen, which pays the largest amount the
    pieces can make without going over the tips."""
    if not isinstance(paid, int) or isinstance(paid, bool) or paid < 0:
        return 'VALIDATION'
    if paid > due:
        return 'TIPS_CHANGED'
    unpaid = due - paid
    if unpaid < smallest_coin_cents():
        return None
    from app.services import cash_count_svc
    cents = {d['key']: d['cents'] for d in cash_count_svc.denominations(currency)}
    pieces = [cents[k] for k, q in (after_lines or {}).items() if q and q > 0 and k in cents]
    if pieces and min(pieces) <= unpaid:
        return 'TIPS_UNPAID_WITH_CASH'
    return None


def _move(kind, session_id, parts, user_id):
    f, b, k = parts
    m = TipDebtMove(kind=kind, session_id=session_id, floor_cents=f, bar_cents=b, kitchen_cents=k,
                    amount_cents=f + b + k, created_by=user_id)
    db.session.add(m)
    return m


def record_close(session, tonight_tips: int, paid, user_id) -> dict:
    """Record the tips of a close: the four session columns and the moves.

    paid: the tips paid from the drawer (already checked with paid_error), or
    None for a close that counts all tips as paid (the legacy close and a
    count close without tips_paid_cents). Unpaid tips below the smallest coin
    are not a debt (the centavos rule): the close counts as fully paid.

    Paying order: pending first, then tonight's tips. Writes a PAID_AT_CLOSE
    move (split by balance) for the pending paid and an OWED_AT_CLOSE move
    (split by the current percentages) for tonight's unpaid tips: the moves
    of allocate(), the same dry run an open register's projection shows.
    The caller holds the session row lock and commits.
    """
    lock_ledger()
    bal = balances()
    pending_in = sum(bal)
    due = tonight_tips + pending_in
    if paid is None or due - paid < smallest_coin_cents():
        paid = due
    alloc = allocate(tonight_tips, paid, bal, current_pct())
    moves = []
    if sum(alloc['paid_pending']) > 0:
        moves.append(_move(PAID_AT_CLOSE, session.id, tuple(-p for p in alloc['paid_pending']), user_id))
    if sum(alloc['owed_tonight']) > 0:
        moves.append(_move(OWED_AT_CLOSE, session.id, alloc['owed_tonight'], user_id))
    session.tips_due_cents = due
    session.tips_paid_cents = paid
    session.tips_pending_in_cents = pending_in
    session.tips_pending_after_cents = due - paid
    db.session.flush()
    return {
        'tips_due_cents': due,
        'tips_paid_cents': paid,
        'tips_pending_in_cents': pending_in,
        'tips_pending_after_cents': due - paid,
        'pending_in': {'floor_cents': bal[0], 'bar_cents': bal[1], 'kitchen_cents': bal[2]},
        'moves': [m.to_dict() for m in moves],
    }
