"""Pending tips ("propinas pendientes", migration 062) -- against a SCRATCH database.

Bar policy: every tip (card tips too) is paid in cash from the drawer at the
close. When the drawer cannot cover them, the unpaid part becomes a debt per
area (floor / bar / kitchen) in tip_debt_moves. The next close pays the
pending tips first, then that night's tips. Expected cash subtracts the tips
actually paid.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Expects migrations up to 062. Run:

    docker run --rm --entrypoint python --network billar-pos_billiardbar_net \\
        -v "$PWD:/repo" -w /repo/backend \\
        -e DATABASE_URL=postgresql://billiard:billiard_secret@postgres:5432/billar_scratch_x \\
        billar-pos-backend -m tests.test_tip_debt
"""
import os
import secrets
import sys
import uuid
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.user import User  # noqa: E402

passed = failed = 0
MIGRATION = Path(__file__).resolve().parents[1] / 'migrations' / 'sql' / '062_pending_tips.sql'
BASE = '/api/v1/cash'
MISSING = object()
UNPAID_MSG = ('Quedan propinas sin pagar y en la caja hay billetes o monedas para pagarlas. '
              'Paga las propinas con ese efectivo.')
COLS = ('tips_due_cents', 'tips_paid_cents', 'tips_pending_in_cents', 'tips_pending_after_cents')
MOVE_COLS = ('id', 'kind', 'session_id', 'floor_cents', 'bar_cents', 'kitchen_cents', 'amount_cents',
             'note', 'created_by', 'authorized_by', 'created_at')


def check(label, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}" + (f"  -- {detail}" if detail else ''))
    else:
        failed += 1
        print(f"FAIL  {label}" + (f"  -- {detail}" if detail else ''))


def scalar(sql, **kw):
    return db.session.execute(text(sql), kw).scalar()


def run_migration():
    """The file has its own BEGIN/COMMIT, so run it on a raw connection."""
    conn = db.engine.raw_connection()
    try:
        conn.cursor().execute(MIGRATION.read_text())
        conn.commit()
    finally:
        conn.close()


def token(user, role):
    return {'Authorization': 'Bearer ' + create_access_token(
        identity=user.id, additional_claims={'role': role, 'name': user.name})}


def make_user(role, pin):
    u = User(username='td_' + uuid.uuid4().hex[:10], name='TD ' + role, role=role, is_active=True)
    u.set_password(secrets.token_urlsafe(16))  # throwaway scratch-DB user
    u.set_pin(pin)
    db.session.add(u)
    db.session.commit()
    return u


def lines(**qty):
    return [{'key': k, 'qty': v} for k, v in qty.items()]


def set_setting(key, value):
    db.session.execute(text("INSERT INTO settings (key, value) VALUES (:k, :v) "
                            "ON CONFLICT (key) DO UPDATE SET value = :v"), {'k': key, 'v': value})
    db.session.commit()


def get_setting(key):
    row = db.session.execute(text("SELECT value FROM settings WHERE key = :k"), {'k': key}).first()
    return None if row is None else row[0]


def restore_setting(key, value):
    if value is None:
        db.session.execute(text("DELETE FROM settings WHERE key = :k"), {'k': key})
    else:
        db.session.execute(text("UPDATE settings SET value = :v WHERE key = :k"), {'k': key, 'v': value})
    db.session.commit()


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    old_admin_pin = adm.pin_hash
    created_users, own_sessions, own_tickets = [], [], []
    parked, parked_moves = [], []
    old_flag = get_setting('cash.count_by_denomination')
    old_currency = get_setting('venue.currency')
    old_pct = db.session.execute(text(
        "SELECT floor_pct, bar_pct, kitchen_pct FROM tip_distribution_config WHERE id = 1")).first()
    has_table = scalar("SELECT to_regclass('tip_debt_moves')") is not None
    try:
        adm.set_pin('8462')  # restored in finally
        db.session.commit()
        mgr = make_user('MANAGER', '6182')
        created_users = [mgr]
        HA, HM = token(adm, 'ADMIN'), token(mgr, 'MANAGER')

        # The test owns every session: park the other OPEN ones (restored in
        # finally). It also needs an empty ledger: park existing moves too.
        parked = [r[0] for r in db.session.execute(text("SELECT id FROM cash_sessions WHERE status = 'OPEN'")).all()]
        db.session.execute(text("UPDATE cash_sessions SET status = 'CLOSED' WHERE status = 'OPEN'"))
        if has_table:
            parked_moves = [dict(r._mapping) for r in db.session.execute(text(
                f"SELECT {', '.join(MOVE_COLS)} FROM tip_debt_moves")).all()]
            db.session.execute(text("DELETE FROM tip_debt_moves"))
        db.session.commit()
        set_setting('venue.currency', 'MXN')
        set_setting('cash.count_by_denomination', 'on')
        if old_pct is None:
            db.session.execute(text("INSERT INTO tip_distribution_config (id, floor_pct, bar_pct, kitchen_pct) "
                                    "VALUES (1, 30, 40, 30)"))
        else:
            db.session.execute(text("UPDATE tip_distribution_config SET floor_pct = 30, bar_pct = 40, "
                                    "kitchen_pct = 30 WHERE id = 1"))
        db.session.commit()

        # ===== Section 1: migration 062, ledger, the close, expected cash ====
        try:
            run_migration()
            run_migration()
            n = scalar("SELECT count(*) FROM schema_migrations WHERE version = '062'")
            check('1.1a running 062 twice raises nothing; one 062 row', n == 1, f'rows={n}')
        except Exception as e:
            check('1.1a running 062 twice raises nothing; one 062 row', False, repr(e))
        db.session.rollback()
        cols = {r[0]: (r[1], r[2]) for r in db.session.execute(text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'cash_sessions' AND column_name = ANY(:c)"), {'c': list(COLS)}).all()}
        cons = {r[0] for r in db.session.execute(text(
            "SELECT conname FROM pg_constraint WHERE conrelid = to_regclass('tip_debt_moves')")).all()}
        idx = {r[0] for r in db.session.execute(text(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'tip_debt_moves'")).all()}
        check('1.1b cash_sessions has the four nullable integer tip columns',
              all(cols.get(c) == ('integer', 'YES') for c in COLS), f'{cols}')
        check('1.1c tip_debt_moves has ck_tip_debt_moves_kind, ck_tip_debt_moves_sum, ix_tip_debt_moves_session_id',
              {'ck_tip_debt_moves_kind', 'ck_tip_debt_moves_sum'} <= cons and 'ix_tip_debt_moves_session_id' in idx,
              f'{sorted(cons)} {sorted(idx)}')
        for label, row in (('sum', ('OWED_AT_CLOSE', 1, 1, 1, 4)), ('kind', ('LOAN', 1, 1, 1, 3))):
            try:
                db.session.execute(text(
                    "INSERT INTO tip_debt_moves (id, kind, floor_cents, bar_cents, kitchen_cents, amount_cents, "
                    "created_by) VALUES (:i, :k, :f, :b, :c, :a, :u)"),
                    {'i': str(uuid.uuid4()), 'k': row[0], 'f': row[1], 'b': row[2], 'c': row[3], 'a': row[4],
                     'u': mgr.id})
                db.session.commit()
                ok = False
            except Exception:
                db.session.rollback()
                ok = True
            check(f'1.1d a move with a bad {label} is refused by the database',
                  ok and scalar("SELECT to_regclass('tip_debt_moves')") is not None)

        from app.services import tip_debt_svc  # noqa: E402
        check('1.2a split(1001, (30,40,30)) == (300, 400, 301)',
              tip_debt_svc.split(1001, (30, 40, 30)) == (300, 400, 301), f'{tip_debt_svc.split(1001, (30, 40, 30))}')
        check('1.2b split_by_balance(100, (50,0,150)) == (25, 0, 75)',
              tip_debt_svc.split_by_balance(100, (50, 0, 150)) == (25, 0, 75),
              f'{tip_debt_svc.split_by_balance(100, (50, 0, 150))}')
        sb = tip_debt_svc.split_by_balance(2, (1, 1, 1))
        check('1.2c split_by_balance(2, (1,1,1)) adds up and never takes more than an area holds',
              sum(sb) == 2 and all(0 <= p <= 1 for p in sb), f'{sb}')
        check('1.2d smallest coin in MXN is 50 cents', tip_debt_svc.smallest_coin_cents() == 50)

        # ── helpers for nights ────────────────────────────────────────────
        def open_night(count=None, legacy_fund=None):
            body = {'count': count} if count is not None else {'opening_fund_cents': legacy_fund}
            r = client.post(f'{BASE}/open', json=body, headers=HM)
            sid = (r.get_json() or {}).get('id')
            if sid:
                own_sessions.append(sid)
            return r.status_code, sid

        def add_tip(sid, cents):
            tid = str(uuid.uuid4())
            own_tickets.append(tid)
            db.session.execute(text(
                "INSERT INTO tickets (id, status, opened_by, opened_at, closed_by, closed_at, ticket_type, "
                "payment_type, total_cents, tip_cents, tip_source) "
                "SELECT :i, 'CLOSED', :u, s.opened_at, :u, s.opened_at, 'TABLE', 'CARD', 0, :t, 'CARD' "
                "FROM cash_sessions s WHERE s.id = :s"), {'i': tid, 'u': mgr.id, 't': cents, 's': sid})
            db.session.commit()

        def close(after, paid=MISSING):
            body = {'count': after, 'drawer_left': [], 'notes': 'prueba'}
            if paid is not MISSING:
                body['tips_paid_cents'] = paid
            r = client.post(f'{BASE}/close', json=body, headers=HM)
            db.session.expire_all()
            return r.status_code, (r.get_json() or {})

        def summ(sid=None):
            u = f'{BASE}/{sid}/summary' if sid else f'{BASE}/current/summary'
            r = client.get(u, headers=HA)
            return (r.get_json() or {}).get('summary', {})

        def stored(sid):
            db.session.expire_all()
            row = db.session.execute(text(f"SELECT {', '.join(COLS)} FROM cash_sessions WHERE id = :s"),
                                     {'s': sid}).first()
            return tuple(row) if row else None

        def moves(sid):
            return [tuple(r) for r in db.session.execute(text(
                "SELECT kind, floor_cents, bar_cents, kitchen_cents, amount_cents FROM tip_debt_moves "
                "WHERE session_id = :s ORDER BY kind"), {'s': sid}).all()]

        def bal():
            db.session.expire_all()
            return tip_debt_svc.balances()

        def status(sid):
            return scalar("SELECT status FROM cash_sessions WHERE id = :s", s=sid)

        # 1.3 the drawer covers the tips.
        c, s13 = open_night(lines(B500=1))
        add_tip(s13, 30000)
        code, j = close(lines(B200=1), 30000)
        sm = summ(s13)
        check('1.3 tips 300, drawer covers them, paid 300 -> pending_after 0, no moves, over/short 0',
              c == 201 and code == 200 and stored(s13) == (30000, 30000, 0, 0) and moves(s13) == []
              and sm.get('cash_over_short_cents') == 0 and sm.get('tips_paid_cents') == 30000
              and sm.get('tips_pending_after_cents') == 0, f'{code} {j.get("error")} {stored(s13)} {moves(s13)} '
              f'{sm.get("cash_over_short_cents")}')

        # 1.5 the drawer covers everything but the centavos.
        c, s15 = open_night(lines(B500=1))
        add_tip(s15, 30040)
        code, j = close(lines(B200=1), 30000)
        sm = summ(s15)
        check('1.5 tips 300.40, paid 30000, cash left (unpaid 40 < coin 50) -> no refusal, no debt, fully paid, '
              'over/short +0.40 (the centavos stay in the drawer)',
              code == 200 and stored(s15) == (30040, 30040, 0, 0) and moves(s15) == [] and bal() == (0, 0, 0)
              and sm.get('tips_pending_after_cents') == 0 and sm.get('cash_over_short_cents') == 40,
              f'{code} {j.get("error")} {stored(s15)} {moves(s15)} {sm.get("cash_over_short_cents")}')

        # 1.6 / 1.10 refusals on one open session (tips 300, drawer 300).
        c, s16 = open_night(lines(B200=1, B100=1))
        add_tip(s16, 30000)
        code, j = close(lines(B100=1), 20000)
        check('1.6 tips 300, paid 200 but 100 still in the drawer -> 422 TIPS_UNPAID_WITH_CASH, session OPEN',
              code == 422 and j.get('error') == 'TIPS_UNPAID_WITH_CASH'
              and j.get('message') == UNPAID_MSG
              and status(s16) == 'OPEN' and moves(s16) == [] and stored(s16) == (None, None, None, None)
              and scalar("SELECT count(*) FROM cash_counts WHERE session_id = :s AND kind <> 'OPENING'", s=s16) == 0,
              f'{code} {j}')
        ok = True
        for bad in (-1, 'x', True, 1.5, None):
            code, j = close([], bad)
            if not (code == 422 and j == {'error': 'VALIDATION', 'field': 'tips_paid_cents',
                                          'message': 'Propinas pagadas inválidas.'} and status(s16) == 'OPEN'):
                ok = False
                print('   tips_paid_cents', repr(bad), code, j)
        code, j = close([], 30001)
        if not (code == 422 and j == {'error': 'TIPS_CHANGED', 'field': 'tips_paid_cents',
                                      'message': 'Las propinas cambiaron. Vuelve a cargar y cierra otra vez.'}
                and status(s16) == 'OPEN' and moves(s16) == [] and stored(s16) == (None, None, None, None)):
            ok = False
            print('   tips_paid_cents due+1', code, j)
        check('1.10a tips_paid_cents -1, "x", True, 1.5, null -> 422 VALIDATION; due+1 (tips changed) -> 422 '
              'TIPS_CHANGED; field tips_paid_cents, session OPEN, nothing written', ok)
        code, j = close([], 30000)
        check('1.6b the same close paying all 300 with an empty drawer -> 200, no debt',
              code == 200 and stored(s16) == (30000, 30000, 0, 0) and bal() == (0, 0, 0), f'{code} {j.get("error")}')

        # 1.12 no exact change: the drawer holds only pieces bigger than the
        # unpaid tips. The manager cannot make change, so the unpaid part is a
        # debt (no refusal). Each case starts and ends with an empty ledger.
        def clear_ledger():
            db.session.execute(text("DELETE FROM tip_debt_moves"))  # the test owns the ledger
            db.session.commit()

        def dist(sm):
            d = sm.get('tip_distribution') or {}
            return (tuple(d.get(k) for k in ('floor_cents', 'bar_cents', 'kitchen_cents')),
                    tuple(d.get(k) for k in ('floor_pending_cents', 'bar_pending_cents', 'kitchen_pending_cents')))

        c, x1 = open_night(lines(B200=1))
        add_tip(x1, 15000)
        code, j = close(lines(B100=1), 10000)
        sm = summ(x1)
        check('1.12a tips 150, after-tips {100}, paid 100 -> 200, OWED_AT_CLOSE 50 split 30/40/30, '
              'stored (15000, 10000, 0, 5000), over/short 0, slip paid 30/40/30 pending 15/20/15',
              code == 200 and moves(x1) == [('OWED_AT_CLOSE', 1500, 2000, 1500, 5000)]
              and stored(x1) == (15000, 10000, 0, 5000) and sm.get('cash_over_short_cents') == 0
              and bal() == (1500, 2000, 1500)
              and dist(sm) == ((3000, 4000, 3000), (1500, 2000, 1500)),
              f'{code} {j} {moves(x1)} {stored(x1)} {sm.get("cash_over_short_cents")} {dist(sm)}')
        clear_ledger()

        c, x2 = open_night(lines(B500=1))
        add_tip(x2, 30000)
        code, j = close(lines(B500=1), 0)
        sm = summ(x2)
        check('1.12b tips 300, after-tips {500}, paid 0 -> 200, debt 300, over/short 0',
              code == 200 and moves(x2) == [('OWED_AT_CLOSE', 9000, 12000, 9000, 30000)]
              and stored(x2) == (30000, 0, 0, 30000) and sm.get('cash_over_short_cents') == 0
              and dist(sm) == ((0, 0, 0), (9000, 12000, 9000)),
              f'{code} {j} {moves(x2)} {stored(x2)} {sm.get("cash_over_short_cents")} {dist(sm)}')
        clear_ledger()

        c, x3 = open_night(lines(B500=1, B100=1))
        add_tip(x3, 30000)
        code, j = close(lines(B500=1, B100=1), 0)
        check('1.12c tips 300, after-tips {500, 100}, paid 0 -> 422 TIPS_UNPAID_WITH_CASH (the 100 pays part), '
              'session OPEN, nothing written',
              code == 422 and j.get('error') == 'TIPS_UNPAID_WITH_CASH' and j.get('message') == UNPAID_MSG
              and status(x3) == 'OPEN' and moves(x3) == [] and stored(x3) == (None, None, None, None)
              and bal() == (0, 0, 0), f'{code} {j}')
        code, j = close(lines(B500=1), 10000)   # pays 100 of 300, 200 owed: no 200 piece left
        check('1.12c2 the same night paying 100 with {500} left -> 200, debt 200',
              code == 200 and stored(x3) == (30000, 10000, 0, 20000)
              and moves(x3) == [('OWED_AT_CLOSE', 6000, 8000, 6000, 20000)], f'{code} {j} {stored(x3)}')
        clear_ledger()

        c, x4 = open_night(lines(B200=1, B100=1))
        add_tip(x4, 25000)
        code, j = close(lines(B200=1), 10000)
        sm = summ(x4)
        check('1.12d tips 250, after-tips {200}, paid 100 -> 200, debt 150, over/short 0',
              code == 200 and moves(x4) == [('OWED_AT_CLOSE', 4500, 6000, 4500, 15000)]
              and stored(x4) == (25000, 10000, 0, 15000) and sm.get('cash_over_short_cents') == 0,
              f'{code} {j} {moves(x4)} {stored(x4)} {sm.get("cash_over_short_cents")}')
        clear_ledger()

        c, x5 = open_night(lines(B200=1, B100=1))
        add_tip(x5, 10040)
        code, j = close(lines(B200=1), 10000)
        check('1.12e tips 100.40, after-tips {200}, paid 100 -> 200, fully paid (unpaid 40 < coin), no move',
              code == 200 and stored(x5) == (10040, 10040, 0, 0) and moves(x5) == [] and bal() == (0, 0, 0),
              f'{code} {j} {stored(x5)} {moves(x5)}')

        c, x6 = open_night(lines(B100=1))
        add_tip(x6, 20000)
        close([], 10000)                       # owes 100
        c, x7 = open_night(lines(B500=1))
        code, j = close(lines(B500=1), 0)      # tonight 0, pending 100, only a 500 left
        sm = summ(x7)
        check('1.12f pending 100, tonight 0, after-tips {500}, paid 0 -> 200, no new move, '
              'stored (10000, 0, 10000, 10000), slip pending 30/40/30',
              code == 200 and moves(x7) == [] and stored(x7) == (10000, 0, 10000, 10000)
              and bal() == (3000, 4000, 3000) and dist(sm) == ((0, 0, 0), (3000, 4000, 3000)),
              f'{code} {j} {moves(x7)} {stored(x7)} {bal()} {dist(sm)}')
        clear_ledger()

        # 1.13 the rule itself, called directly (MXN).
        pe = tip_debt_svc.paid_error
        cases = (
            ((10000, 15000, {'B100': 1}), None),                       # 50 unpaid, only a 100 left
            ((0, 30000, {'B500': 1}), None),                           # 300 unpaid, only a 500 left
            ((0, 30000, {'B500': 1, 'B100': 1}), 'TIPS_UNPAID_WITH_CASH'),
            ((10000, 30000, {'B500': 1, 'B200': 1}), 'TIPS_UNPAID_WITH_CASH'),  # 200 == unpaid
            ((29000, 30000, {'B500': 1, 'C10': 2}), 'TIPS_UNPAID_WITH_CASH'),   # coin/bill mix: a 10 coin fits
            ((29900, 30000, {'B500': 1, 'C2': 1}), None),              # 1 unpaid, smallest piece 2
            ((29960, 30000, {'C0.50': 3}), None),                      # 0.40 unpaid < coin: centavos
            ((0, 30000, {'B100': 0}), None),                           # a zero row is no piece
            ((0, 30000, {}), None),                                    # empty drawer
            ((30001, 30000, {}), 'TIPS_CHANGED'),
            ((-1, 30000, {}), 'VALIDATION'),
            ((True, 30000, {}), 'VALIDATION'),
            ((1.5, 30000, {}), 'VALIDATION'),
        )
        bad_cases = [(a, want, pe(*a, 'MXN')) for a, want in cases if pe(*a, 'MXN') != want]
        check('1.13 paid_error: refuses only when a piece left fits in the unpaid tips; centavos, '
              'TIPS_CHANGED and VALIDATION as specified', not bad_cases, f'{bad_cases}')

        # 1.4 the drawer cannot cover the tips.
        c, s14 = open_night(lines(B200=1))
        add_tip(s14, 30000)
        code, j = close([], 20000)
        sm = summ(s14)
        check('1.4 tips 300, drawer 200, paid 200, after-tips empty -> OWED_AT_CLOSE 100 split 30/40/30, '
              'pending_after 100, over/short 0',
              code == 200 and moves(s14) == [('OWED_AT_CLOSE', 3000, 4000, 3000, 10000)]
              and stored(s14) == (30000, 20000, 0, 10000) and sm.get('tips_pending_after_cents') == 10000
              and sm.get('cash_over_short_cents') == 0 and sm.get('expected_cash_cents') == 0
              and bal() == (3000, 4000, 3000),
              f'{code} {j.get("error")} {moves(s14)} {stored(s14)} {sm.get("cash_over_short_cents")}')
        check('1.4b slip of that night: paid per area 60/80/60 (adds up to tips paid 200), pending 30/40/30',
              dist(sm) == ((6000, 8000, 6000), (3000, 4000, 3000)) and sum(dist(sm)[0]) == stored(s14)[1]
              and (sm.get('tip_distribution') or {}).get('total_cents') == 20000, f'{dist(sm)}')

        # 1.7 legacy close with debt: all paid, pending included.
        set_setting('cash.count_by_denomination', 'off')
        try:
            c, s17 = open_night(legacy_fund=50000)
            so = summ()
            exp = so.get('expected_cash_cents')
            r = client.post(f'{BASE}/close', json={'closing_cash_counted_cents': exp}, headers=HM)
            db.session.expire_all()
            sm = summ(s17)
            check('1.7 debt 100, legacy close -> pending_after 0, PAID_AT_CLOSE 100, over/short 0 '
                  '(expected subtracts the 100 paid)',
                  c == 201 and r.status_code == 200 and exp == 40000 and so.get('tip_payout_cents') == 10000
                  and moves(s17) == [('PAID_AT_CLOSE', -3000, -4000, -3000, -10000)]
                  and stored(s17) == (10000, 10000, 10000, 0) and bal() == (0, 0, 0)
                  and sm.get('cash_over_short_cents') == 0 and sm.get('tips_pending_after_cents') == 0,
                  f'{c} {r.status_code} exp={exp} {moves(s17)} {stored(s17)} {sm.get("cash_over_short_cents")}')
        finally:
            set_setting('cash.count_by_denomination', 'on')

        # 1.8 three nights; 1.11 the summary of an open session with debt.
        never_negative = True
        c, n1 = open_night(lines(B200=1))
        add_tip(n1, 30000)
        code1, _ = close([], 20000)
        b1 = bal()
        never_negative &= min(b1) >= 0
        c, n2 = open_night(lines(B50=1))
        add_tip(n2, 10000)
        so = summ()
        # Task 6: an open register projects the tips its drawer can pay (fund
        # 50 of 200 due): expected 0, not 50 - 200 (the old "pay everything
        # due" rule, disproved by the owner's hand check).
        check('1.11 open session summary: tips_pending_in_cents 100, tip_payout_cents == tonight + pending_in, '
              'tip_debt split, tips_paid/pending_after null; the drawer (50) pays 50 of the 200 due: '
              'expected 0, projected paid 50, projected pending 150',
              so.get('tips_pending_in_cents') == 10000 and so.get('total_tips_cents') == 10000
              and so.get('tip_payout_cents') == 20000
              and so.get('tip_debt') == {'floor_cents': 3000, 'bar_cents': 4000, 'kitchen_cents': 3000}
              and so.get('tips_paid_cents') is None and so.get('tips_pending_after_cents') is None
              and so.get('expected_cash_cents') == 0 and so.get('tips_projected_paid_cents') == 5000
              and so.get('tips_projected_pending_cents') == 15000,
              f"{ {k: so.get(k) for k in ('tips_pending_in_cents', 'tip_payout_cents', 'tip_debt', 'expected_cash_cents', 'tips_projected_paid_cents', 'tips_projected_pending_cents')} }")
        check('1.11b open session slip: to pay per area = tonight split + pending (60/80/60), adds up to '
              'tip_payout_cents', dist(so)[0] == (6000, 8000, 6000) and sum(dist(so)[0]) == so.get('tip_payout_cents')
              and (so.get('tip_distribution') or {}).get('total_cents') == 20000, f'{dist(so)}')
        code2, _ = close([], 5000)
        sm2 = summ(n2)
        check('1.8b night 2 (fund 50, pays 50 of the pending): over/short 0, slip paid 15/20/15, '
              'pending left 45/60/45 (adds up to pending_after 150)',
              sm2.get('cash_over_short_cents') == 0
              and dist(sm2) == ((1500, 2000, 1500), (4500, 6000, 4500)),
              f'{sm2.get("cash_over_short_cents")} {dist(sm2)}')
        b2 = bal()
        never_negative &= min(b2) >= 0
        m2 = moves(n2)
        c, n3 = open_night(lines(B1000=1))
        add_tip(n3, 20000)
        code3, _ = close(lines(B500=1, B100=1, B50=1), 35000)
        b3 = bal()
        never_negative &= min(b3) >= 0
        sm3 = summ(n3)
        check('1.8 three nights: owes 100, then 150 (pays 50 of pending first, owes its 100), '
              'then pays 150 pending first and its own 200 -> balance 0, no area negative',
              code1 == code2 == code3 == 200 and b1 == (3000, 4000, 3000) and b2 == (4500, 6000, 4500)
              and m2 == [('OWED_AT_CLOSE', 3000, 4000, 3000, 10000), ('PAID_AT_CLOSE', -1500, -2000, -1500, -5000)]
              and stored(n2) == (20000, 5000, 10000, 15000)
              and moves(n3) == [('PAID_AT_CLOSE', -4500, -6000, -4500, -15000)]
              and stored(n3) == (35000, 35000, 15000, 0) and b3 == (0, 0, 0) and never_negative
              and sm3.get('cash_over_short_cents') == 0 and sm3.get('tips_pending_in_cents') == 15000
              and sm3.get('tip_debt') == {'floor_cents': 4500, 'bar_cents': 6000, 'kitchen_cents': 4500},
              f'{code1} {code2} {code3} {b1} {b2} {m2} {stored(n2)} {moves(n3)} {stored(n3)} {b3} '
              f'{sm3.get("cash_over_short_cents")} {sm3.get("tip_debt")}')
        check('1.8c night 3 slip: paid per area 105/140/105 (pending first + its own), adds up to tips paid 350, '
              'pending 0', dist(sm3) == ((10500, 14000, 10500), (0, 0, 0))
              and sum(dist(sm3)[0]) == stored(n3)[1], f'{dist(sm3)}')

        # 1.9 the percentages change between the debt and its payment.
        c, p1 = open_night(lines(B200=1))
        add_tip(p1, 30000)
        close([], 20000)
        db.session.execute(text("UPDATE tip_distribution_config SET floor_pct = 50, bar_pct = 25, "
                                "kitchen_pct = 25 WHERE id = 1"))
        db.session.commit()
        c, p2 = open_night(lines(B200=1))
        code, j = close(lines(B100=1), 10000)
        check('1.9 debt split at 30/40/30, pct changed to 50/25/25, next close pays it by balance '
              '(-30/-40/-30), not the new pct',
              code == 200 and moves(p2) == [('PAID_AT_CLOSE', -3000, -4000, -3000, -10000)] and bal() == (0, 0, 0),
              f'{code} {j.get("error")} {moves(p2)} {bal()}')
        db.session.execute(text("UPDATE tip_distribution_config SET floor_pct = 30, bar_pct = 40, "
                                "kitchen_pct = 30 WHERE id = 1"))
        db.session.commit()

        # 1.10b the phone's count close (no tips_paid_cents): all tips paid,
        # pending included, as today. PROVISIONAL: the brief says 422 here,
        # but the phone sends count closes without this field.
        c, q1 = open_night(lines(B200=1))
        add_tip(q1, 30000)
        close([], 20000)
        c, q2 = open_night(lines(B200=1))
        add_tip(q2, 5000)
        code, j = close(lines(B50=1))
        check('1.10b count close without tips_paid_cents (the phone) -> 200, all paid, pending cleared',
              code == 200 and stored(q2) == (15000, 15000, 10000, 0)
              and moves(q2) == [('PAID_AT_CLOSE', -3000, -4000, -3000, -10000)] and bal() == (0, 0, 0),
              f'{code} {j.get("error")} {stored(q2)} {moves(q2)}')

        # ===== Section 2: owner payment, balance endpoint, analytics, email ====
        from app.analytics_views import ensure_analytics_views  # noqa: E402
        from app.services import email_report_svc as er  # noqa: E402
        from datetime import datetime, timedelta, timezone as tz  # noqa: E402
        views_ok = ensure_analytics_views(db)
        check('2.0 analytics views installed', views_ok is True)

        # Debt of 150: a night with tips 350, drawer 200, paid 200.
        c, d1 = open_night(lines(B200=1))
        add_tip(d1, 35000)
        code, j = close([], 20000)
        check('2.0b setup: debt 150 split 45/60/45', code == 200 and bal() == (4500, 6000, 4500),
              f'{code} {j.get("error")} {bal()}')

        def get_debt(h):
            r = client.get(f'{BASE}/tip-debt', headers=h)
            return r.status_code, (r.get_json() or {})

        def pay(amount, note='pago del dueño', pin='8462', h=None):
            body = {'amount_cents': amount, 'note': note, 'pin': pin}
            r = client.post(f'{BASE}/tip-debt/payments', json=body, headers=h or HA)
            db.session.expire_all()
            return r.status_code, (r.get_json() or {})

        def n_moves():
            return scalar("SELECT count(*) FROM tip_debt_moves")

        cm, jm = get_debt(HM)
        ca, ja = get_debt(HA)
        check('2.1 GET /cash/tip-debt: manager sees balance and areas, no moves; admin also sees moves',
              cm == 200 and jm == {'balance_cents': 15000, 'floor_cents': 4500, 'bar_cents': 6000,
                                   'kitchen_cents': 4500}
              and ca == 200 and ja.get('balance_cents') == 15000 and len(ja.get('moves', [])) == min(50, n_moves())
              and ja['moves'][0]['kind'] == 'OWED_AT_CLOSE' and ja['moves'][0]['session_id'] == d1
              and [m['created_at'] for m in ja['moves']] == sorted((m['created_at'] for m in ja['moves']),
                                                                    reverse=True), f'{cm} {jm} {ca}')

        n0 = n_moves()
        code, j = pay(5000, h=HM)
        c401, j401 = pay(5000, pin='1357')
        bad_pin_rows = scalar("SELECT count(*) FROM audit_log WHERE action = 'TIP_DEBT_BAD_PIN'")
        check('2.4 manager POST -> 403; wrong PIN -> 401 INVALID_PIN + audit TIP_DEBT_BAD_PIN; nothing recorded',
              code == 403 and c401 == 401 and j401.get('error') == 'INVALID_PIN' and bad_pin_rows == 1
              and n_moves() == n0 and bal() == (4500, 6000, 4500), f'{code} {c401} {j401} {bad_pin_rows}')

        code, j = pay(6000)
        mv = db.session.execute(text(
            "SELECT kind, floor_cents, bar_cents, kitchen_cents, amount_cents, note, session_id, created_by, "
            "authorized_by FROM tip_debt_moves WHERE kind = 'PAID_BY_OWNER'")).all()
        audit = scalar("SELECT count(*) FROM audit_log WHERE action = 'TIP_DEBT_PAID_BY_OWNER' AND user_id = :u",
                       u=adm.id)
        ca, ja = get_debt(HA)
        check('2.2 owner pays 60 of 150 -> PAID_BY_OWNER (-18/-24/-18) by balance, balance 90, audit row, '
              'newest move first',
              code == 201 and len(mv) == 1 and tuple(mv[0][:5]) == ('PAID_BY_OWNER', -1800, -2400, -1800, -6000)
              and mv[0][5] == 'pago del dueño' and mv[0][6] is None and mv[0][7] == adm.id and mv[0][8] == adm.id
              and bal() == (2700, 3600, 2700) and audit == 1 and ja.get('balance_cents') == 9000
              and [m['kind'] for m in ja['moves'][:2]] == ['PAID_BY_OWNER', 'OWED_AT_CLOSE'],
              f'{code} {j} {mv} {audit} {ja.get("balance_cents")}')

        n0 = n_moves()
        audit0 = scalar("SELECT count(*) FROM audit_log WHERE action = 'TIP_DEBT_PAID_BY_OWNER'")
        ok = True
        for amount, note in ((9001, 'x'), (0, 'x'), (-5, 'x'), (True, 'x'), ('50', 'x'), (1.5, 'x'),
                             (None, 'x'), (100, ''), (100, '   '), (100, 'n' * 501), (100, None)):
            code, j = pay(amount, note)
            field = 'note' if amount == 100 else 'amount_cents'
            if not (code == 422 and j.get('error') == 'VALIDATION' and j.get('field') == field):
                ok = False
                print('   pay', repr(amount), repr(note)[:20], code, j)
        code, j = pay(9001)
        check('2.3 owner pays 91 when the balance is 90, or a bad amount/note -> 422, nothing recorded',
              ok and code == 422 and j == {'error': 'VALIDATION', 'field': 'amount_cents',
                                           'message': 'El monto debe ser entre $0.01 y lo pendiente.'}
              and n_moves() == n0 and bal() == (2700, 3600, 2700)
              and scalar("SELECT count(*) FROM audit_log WHERE action = 'TIP_DEBT_PAID_BY_OWNER'") == audit0,
              f'{code} {j} {n_moves()} {n0}')

        # 2.5 analytics parity: the view's over/short equals the POS for the
        # sessions of 1.4, 1.7 and 1.8 (and the other closes).
        ensure_analytics_views(db)
        db.session.expire_all()
        parity, detail = True, []
        for label, sid in (('1.4', s14), ('1.7', s17), ('1.8a', n1), ('1.8b', n2), ('1.8c', n3), ('1.3', s13)):
            pos = summ(sid).get('cash_over_short_cents')
            vd = scalar("SELECT diferencia_mxn FROM v_bola8_flujo_caja WHERE session_id = :s", s=sid)
            same = vd is not None and pos is not None and vd == Decimal(pos) / 100
            parity &= same
            detail.append(f'{label}: view={vd} pos={pos}')
        check('2.5 analytics view diferencia_mxn == POS cash_over_short_cents for the sessions of 1.4, 1.7, 1.8',
              parity, '; '.join(detail))
        vo = scalar("SELECT diferencia_mxn FROM v_bola8_flujo_caja WHERE session_id = :s", s=s14)
        check('2.5b the view is exact where the old formula was wrong (1.4: tips 300 but 200 paid)',
              vo == Decimal('0.00'), f'{vo}')

        # 2.5c the owner's cash-flow endpoint reports the tips actually paid
        # (what expected cash subtracts), not tonight's total tips.
        rr = client.get(f'{BASE.replace("/cash", "")}/analytics/cash-flow?from=2000-01-01&to=2100-01-01',
                        headers=HA)
        jj = rr.get_json() or {}
        rows = {x.get('session_id'): x for x in (jj.get('sesiones') or jj.get('sessions') or [])}
        got = rows.get(s14, {}).get('propinas_pagadas_cents')
        check('2.5c analytics cash-flow: session 1.4 (tips 300, paid 200) shows tips paid 20000, like the POS',
              rr.status_code == 200 and got == 20000, f'{rr.status_code} {got} keys={sorted(jj)[:8]}')

        # 2.6 email line.
        lbl = '2.6 email: balance > 0 -> "Propinas pendientes" line with the amount and areas; 0 -> no line'
        try:
            now = datetime.now(tz.utc)
            es = er._summary(now - timedelta(hours=1), now + timedelta(hours=1))
            h1 = er._build_html('hoy', es, [], [], [], {})
            ok_line = ('Propinas pendientes' in h1 and '$90.00' in h1 and 'piso $27.00' in h1
                       and 'barra $36.00' in h1 and 'cocina $27.00' in h1)
            code, j = pay(9000, 'liquidación')
            es0 = er._summary(now - timedelta(hours=1), now + timedelta(hours=1))
            h0 = er._build_html('hoy', es0, [], [], [], {})
            check(lbl, ok_line and code == 201 and 'Propinas pendientes' not in h0 and bal() == (0, 0, 0),
                  f'{ok_line} {code} {bal()}')
        except Exception as e:
            db.session.rollback()
            check(lbl, False, repr(e))

        n0 = n_moves()
        code, j = pay(1)
        check('2.3b owner pays any amount when the balance is 0 -> 422, nothing recorded',
              code == 422 and j.get('field') == 'amount_cents' and n_moves() == n0 and bal() == (0, 0, 0),
              f'{code} {j}')

        # 2.7 the factory template empties tip_debt_moves (it references cash_sessions).
        ft = (Path(__file__).resolve().parents[2] / 'scripts' / 'deploy' / 'factory_template.sql').read_text()
        trunc = ft.split('TRUNCATE TABLE', 1)[1].split('RESTART IDENTITY', 1)[0]
        trunc_names = {w.strip().rstrip(',') for w in trunc.split()}
        check('2.7 factory TRUNCATE list has tip_debt_moves', 'tip_debt_moves' in trunc_names)

        # 2.8 tip percentages must each be a whole number 0..100.
        def put_pct(f, b, k):
            r = client.put(f'{BASE}/tip-distribution', json={'floor_pct': f, 'bar_pct': b, 'kitchen_pct': k},
                           headers=HM)
            db.session.expire_all()
            return r.status_code, (r.get_json() or {})

        def pct_row():
            return tuple(db.session.execute(text(
                "SELECT floor_pct, bar_pct, kitchen_pct FROM tip_distribution_config WHERE id = 1")).first())

        ok = True
        for triple in ((-10, 60, 50), (150, -30, -20), (30.5, 39.5, 30), ('30', 40, 30), (True, 69, 30),
                       (None, 70, 30), (101, 0, -1)):
            code, j = put_pct(*triple)
            if not (code == 422 and j.get('error') == 'VALIDATION' and pct_row() == (30, 40, 30)):
                ok = False
                print('   pct', triple, code, j, pct_row())
        code, j = put_pct(50, 25, 25)
        check('2.8 percentages -10/60/50 (and other non-whole or out-of-range ones) -> 422, nothing changed; '
              '50/25/25 still accepted',
              ok and code == 200 and pct_row() == (50, 25, 25), f'{code} {j} {pct_row()}')
        db.session.execute(text("UPDATE tip_distribution_config SET floor_pct = 30, bar_pct = 40, "
                                "kitchen_pct = 30 WHERE id = 1"))
        db.session.commit()
        # 2.5d an OPEN session carrying debt: view expected == POS expected.
        c, o_debt = open_night(lines(B200=1))
        add_tip(o_debt, 30000)
        close([], 20000)                      # owes 100
        c, o2 = open_night(lines(B50=1))
        add_tip(o2, 10000)
        so = summ()
        ensure_analytics_views(db)
        db.session.expire_all()
        vexp = scalar("SELECT efectivo_esperado_mxn FROM v_bola8_flujo_caja WHERE session_id = :s", s=o2)
        check('2.5d OPEN session with pending debt: view efectivo_esperado_mxn == POS expected_cash_cents / 100',
              so.get('tips_pending_in_cents', 0) > 0 and vexp is not None
              and vexp == Decimal(so.get('expected_cash_cents')) / 100, f'view={vexp} pos={so.get("expected_cash_cents")}')

        # ===== Section 3: the owner pays pending tips FROM THE DRAWER ========
        # (CJ addendum.) A payment taken from the open register is a
        # PAID_FROM_DRAWER move on that register; its expected cash subtracts
        # it, so the close is not short. The close then pays only what is left.
        close([], 5000)                       # closes o2 (2.5d)
        clear_ledger()
        NO_OPEN = {'error': 'NO_OPEN_SESSION',
                   'message': 'No hay caja abierta: este pago tiene que salir de fuera de la caja.'}

        def pay_src(amount, source=MISSING, note='pago de la caja', pin='8462'):
            body = {'amount_cents': amount, 'note': note, 'pin': pin}
            if source is not MISSING:
                body['source'] = source
            r = client.post(f'{BASE}/tip-debt/payments', json=body, headers=HA)
            db.session.expire_all()
            return r.status_code, (r.get_json() or {})

        def n_audit():
            return scalar("SELECT count(*) FROM audit_log WHERE action = 'TIP_DEBT_PAID_BY_OWNER'")

        def view_row(sid):
            ensure_analytics_views(db)
            db.session.expire_all()
            return db.session.execute(text(
                "SELECT efectivo_esperado_mxn, diferencia_mxn, propinas_pendientes_pagadas_caja_mxn "
                "FROM v_bola8_flujo_caja WHERE session_id = :s"), {'s': sid}).first()

        # 3.6 migration 062 on a database where the OLD 062 ran (old kind
        # list): re-running it replaces the constraint; model == SQL == DB.
        import re  # noqa: E402
        from app.models.cash_session import TipDebtMove  # noqa: E402
        kinds = {'OWED_AT_CLOSE', 'PAID_AT_CLOSE', 'PAID_BY_OWNER', 'PAID_FROM_DRAWER'}
        try:
            db.session.execute(text("ALTER TABLE tip_debt_moves DROP CONSTRAINT IF EXISTS ck_tip_debt_moves_kind"))
            db.session.execute(text("ALTER TABLE tip_debt_moves ADD CONSTRAINT ck_tip_debt_moves_kind "
                                    "CHECK (kind IN ('OWED_AT_CLOSE','PAID_AT_CLOSE','PAID_BY_OWNER'))"))
            db.session.commit()
            run_migration()
            run_migration()
            db.session.rollback()
            cdef = scalar("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_tip_debt_moves_kind' "
                          "AND conrelid = 'tip_debt_moves'::regclass")
            n062 = scalar("SELECT count(*) FROM schema_migrations WHERE version = '062'")
            db_kinds = set(re.findall(r"'([A-Z_]+)'", cdef or ''))
            model_ck = [c for c in TipDebtMove.__table__.constraints if c.name == 'ck_tip_debt_moves_kind'][0]
            model_kinds = set(re.findall(r"'([A-Z_]+)'", str(model_ck.sqltext)))
            sql = MIGRATION.read_text()
            sql_kinds = set(re.findall(r"'([A-Z_]+)'", sql.split('ADD CONSTRAINT ck_tip_debt_moves_kind', 1)[1]
                                       .split(';', 1)[0]))
            check('3.6 re-running 062 over the old kind list (twice): one 062 row, the constraint allows '
                  'PAID_FROM_DRAWER; model, SQL and database list the same four kinds',
                  n062 == 1 and db_kinds == model_kinds == sql_kinds == kinds,
                  f'db={sorted(db_kinds)} model={sorted(model_kinds)} sql={sorted(sql_kinds)} n062={n062}')
        except Exception as e:
            db.session.rollback()
            check('3.6 re-running 062 over the old kind list', False, repr(e))

        # Debt 180 (54/72/54): tips 380, drawer 200, paid 200.
        c, e0 = open_night(lines(B200=1))
        add_tip(e0, 38000)
        code, j = close([], 20000)
        check('3.0 setup: debt 180 split 54/72/54', code == 200 and bal() == (5400, 7200, 5400),
              f'{code} {j.get("error")} {bal()}')

        # 3.5 OUTSIDE (explicit) is today's owner payment.
        code, j = pay_src(3000, 'OUTSIDE', note='de la bolsa del dueño')
        check('3.5 source OUTSIDE -> 201, PAID_BY_OWNER with no session (-9/-12/-9), balance 150',
              code == 201 and j.get('kind') == 'PAID_BY_OWNER' and j.get('session_id') is None
              and (j.get('floor_cents'), j.get('bar_cents'), j.get('kitchen_cents')) == (-900, -1200, -900)
              and bal() == (4500, 6000, 4500), f'{code} {j} {bal()}')

        # 3.3 DRAWER with no open register.
        n0, a0 = n_moves(), n_audit()
        code, j = pay_src(6000, 'DRAWER')
        check('3.3 source DRAWER with no open register -> 422 NO_OPEN_SESSION, nothing recorded',
              code == 422 and j == NO_OPEN and n_moves() == n0 and n_audit() == a0
              and bal() == (4500, 6000, 4500), f'{code} {j}')

        # 3.4 any other source.
        ok = True
        for bad in ('BANK', 'drawer', '', 1, True, ['DRAWER']):
            code, j = pay_src(6000, bad)
            if not (code == 422 and j == {'error': 'VALIDATION', 'field': 'source', 'message': 'Origen inválido.'}):
                ok = False
                print('   source', repr(bad), code, j)
        check("3.4 source 'BANK' (or 'drawer', '', 1, True, a list) -> 422 VALIDATION field source, nothing recorded",
              ok and n_moves() == n0 and n_audit() == a0 and bal() == (4500, 6000, 4500))

        # 3.1 DRAWER payment of 60 on an open register with debt 150.
        c, r1 = open_night(lines(B200=1))
        before = summ()
        code, j = pay_src(6000, 'DRAWER')
        after = summ()
        mv = db.session.execute(text(
            "SELECT kind, session_id, floor_cents, bar_cents, kitchen_cents, amount_cents, created_by, authorized_by "
            "FROM tip_debt_moves WHERE kind = 'PAID_FROM_DRAWER'")).all()
        aud = db.session.execute(text(
            "SELECT after_state FROM audit_log WHERE action = 'TIP_DEBT_PAID_BY_OWNER' AND entity_id = :m"),
            {'m': j.get('id')}).scalar()
        vr = view_row(r1)
        check('3.1 DRAWER 60 of 150 on the open register -> 201, PAID_FROM_DRAWER on that register '
              '(-18/-24/-18), balance 90, audit with source DRAWER',
              c == 201 and code == 201 and j.get('kind') == 'PAID_FROM_DRAWER' and j.get('session_id') == r1
              and len(mv) == 1 and tuple(mv[0][:6]) == ('PAID_FROM_DRAWER', r1, -1800, -2400, -1800, -6000)
              and mv[0][6] == adm.id and mv[0][7] == adm.id
              and bal() == (2700, 3600, 2700) and isinstance(aud, dict) and aud.get('source') == 'DRAWER',
              f'{c} {code} {j} {mv} {aud}')
        check('3.1b open register: tips_debt_paid_from_drawer_cents 60; the cash left the drawer (-60) and the '
              'close will pay 60 less pending (tip_payout 150 -> 90), so expected cash = fund - 60 - 90 = 50 '
              '(the -60 is what keeps the close from being short)',
              before.get('tips_debt_paid_from_drawer_cents') == 0
              and after.get('tips_debt_paid_from_drawer_cents') == 6000
              and before.get('tip_payout_cents') == 15000 and after.get('tip_payout_cents') == 9000
              and after.get('expected_cash_cents') == 20000 - 6000 - 9000
              and after.get('expected_cash_cents') == before.get('expected_cash_cents'),
              f"before={ {k: before.get(k) for k in ('tip_payout_cents', 'expected_cash_cents', 'tips_debt_paid_from_drawer_cents')} } "
              f"after={ {k: after.get(k) for k in ('tip_payout_cents', 'expected_cash_cents', 'tips_debt_paid_from_drawer_cents')} }")
        check('3.1c view parity on the open register: efectivo_esperado_mxn == POS expected, '
              'propinas_pendientes_pagadas_caja_mxn 60.00',
              vr is not None and vr[0] == Decimal(after.get('expected_cash_cents')) / 100
              and vr[2] == Decimal('60.00'), f'{vr} pos={after.get("expected_cash_cents")}')

        # 3.2 closing that register with the right count.
        code, j = close(lines(B50=1), 9000)    # 200 - 60 (drawer) - 90 (pending at close) = 50
        sm = summ(r1)
        vr = view_row(r1)
        check('3.2 close: pays only the remaining 90 first (PAID_AT_CLOSE -27/-36/-27), stored '
              '(9000, 9000, 9000, 0), balance 0, over/short 0, summary keeps the 60 from the drawer',
              code == 200 and stored(r1) == (9000, 9000, 9000, 0)
              and moves(r1) == [('PAID_AT_CLOSE', -2700, -3600, -2700, -9000),
                                ('PAID_FROM_DRAWER', -1800, -2400, -1800, -6000)]
              and bal() == (0, 0, 0) and sm.get('cash_over_short_cents') == 0
              and sm.get('expected_cash_cents') == 5000 and sm.get('tips_debt_paid_from_drawer_cents') == 6000,
              f'{code} {j.get("error")} {stored(r1)} {moves(r1)} {bal()} {sm.get("cash_over_short_cents")} '
              f'{sm.get("expected_cash_cents")}')
        check('3.2b the signed slip covers the close only: paid 27/36/27 (adds up to tips paid 90), pending 0/0/0; '
              'pending carried in shown as 27/36/27',
              dist(sm) == ((2700, 3600, 2700), (0, 0, 0))
              and sm.get('tip_debt') == {'floor_cents': 2700, 'bar_cents': 3600, 'kitchen_cents': 2700},
              f'{dist(sm)} {sm.get("tip_debt")}')
        check('3.2c view parity on the closed register: diferencia 0.00, esperado 50.00, from the drawer 60.00',
              vr is not None and vr[1] == Decimal('0.00') and vr[0] == Decimal('50.00') and vr[2] == Decimal('60.00'),
              f'{vr}')

        # ===== Section 4: an OPEN register projects the tips it can pay ======
        # (CJ hand check.) While the register is open, expected cash used to
        # assume every tip due is paid, even when the drawer cannot hold them
        # (fund 800, card tips 985.20 -> expected -185.20). The close pays
        # what the drawer holds and the rest becomes debt, so the open
        # register projects: paid = min(due, max(0, cash before tips)).
        clear_ledger()
        PROJ_KEYS = ('tips_projected_paid_cents', 'tips_projected_pending_cents', 'tip_distribution_projected')

        def pdist(sm):
            d = sm.get('tip_distribution_projected') or {}
            return (tuple(d.get(k) for k in ('floor_cents', 'bar_cents', 'kitchen_cents')),
                    tuple(d.get(k) for k in ('floor_pending_cents', 'bar_pending_cents', 'kitchen_pending_cents')),
                    d.get('total_cents'), d.get('pending_cents'))

        def proj(sm):
            return {k: sm.get(k) for k in ('expected_cash_cents', 'tip_payout_cents', 'tips_projected_paid_cents',
                                           'tips_projected_pending_cents')}

        # 4.0 the pure functions.
        try:
            pp = [tip_debt_svc.projected_paid(98520, 80000), tip_debt_svc.projected_paid(98520, -500),
                  tip_debt_svc.projected_paid(15520, 150000), tip_debt_svc.projected_paid(0, 80000),
                  tip_debt_svc.projected_paid(10040, 10000, 50), tip_debt_svc.projected_paid(10040, 9000, 50),
                  tip_debt_svc.projected_paid(40, -100, 50)]
            al = tip_debt_svc.allocate(10000, 15000, (3000, 4000, 3000), (30, 40, 30))
        except Exception as e:
            pp, al = repr(e), {}
        check('4.0a projected_paid(due, cash before tips) = (min(due, max(0, cash)), rest); unpaid below the '
              'smallest coin counts as paid (centavos rule)',
              pp == [(80000, 18520), (0, 98520), (15520, 0), (0, 0), (10040, 0), (9000, 1040), (40, 0)], f'{pp}')
        check('4.0b allocate(tonight 100, paid 150, pending 30/40/30): pending first by balance, then tonight by '
              'pct; paid per area 45/60/45, pending left 15/20/15, moves as record_close writes them',
              al.get('pay') == (4500, 6000, 4500) and al.get('pending') == (1500, 2000, 1500)
              and al.get('paid_pending') == (3000, 4000, 3000) and al.get('owed_tonight') == (1500, 2000, 1500),
              f'{al}')

        # 4.1 fund 800, no cash sales, card tips 985.20, no pending.
        c, s41 = open_night(lines(B500=1, B200=1, B100=1))
        add_tip(s41, 98520)
        so = summ()
        check('4.1 open register, fund 800, card tips 985.20: expected 0, projected paid 800, projected pending '
              '185.20, tip_payout_cents 985.20 (unchanged: the close screen pays from it)',
              c == 201 and so.get('expected_cash_cents') == 0 and so.get('tips_projected_paid_cents') == 80000
              and so.get('tips_projected_pending_cents') == 18520 and so.get('tip_payout_cents') == 98520
              and so.get('tips_paid_cents') is None, f'{c} {proj(so)}')
        pd41 = pdist(so)
        check('4.2a tip_distribution_projected: paid per area 240/320/240 (adds up to 800), pending 55.56/74.08/55.56 '
              '(adds up to 185.20); tip_distribution still the "to pay" split of 985.20',
              pd41 == ((24000, 32000, 24000), (5556, 7408, 5556), 80000, 18520)
              and dist(so)[0] == (29556, 39408, 29556)
              and (so.get('tip_distribution') or {}).get('total_cents') == 98520, f'{pd41} {dist(so)}')

        # 4.6 view parity on that open register.
        ensure_analytics_views(db)
        db.session.expire_all()
        vr = db.session.execute(text(
            "SELECT efectivo_esperado_mxn, propinas_pagadas_cierre_mxn FROM v_bola8_flujo_caja WHERE session_id = :s"),
            {'s': s41}).first()
        check('4.6 view parity on the open register of 4.1: efectivo_esperado_mxn 0.00 == POS, '
              'propinas_pagadas_cierre_mxn 800.00 (the projection)',
              vr is not None and so.get('expected_cash_cents') is not None
              and vr[0] == Decimal('0.00') == Decimal(so.get('expected_cash_cents')) / 100
              and vr[1] == Decimal('800.00'), f'{vr} pos={so.get("expected_cash_cents")}')

        # 4.2 the close agrees with the projection.
        code, j = close([], 80000)
        sm = summ(s41)
        check('4.2b close counting 800 paid (after-tips count empty): stored pending_after 185.20, OWED_AT_CLOSE '
              'per area == projected pending, over/short 0, the slip == the projection',
              code == 200 and stored(s41) == (98520, 80000, 0, 18520)
              and moves(s41) == [('OWED_AT_CLOSE',) + pd41[1] + (18520,)]
              and sm.get('cash_over_short_cents') == 0 and sm.get('expected_cash_cents') == 0
              and dist(sm) == (pd41[0], pd41[1]),
              f'{code} {j.get("error")} {stored(s41)} {moves(s41)} {sm.get("cash_over_short_cents")} {dist(sm)}')
        check('4.2c a closed register has no projection (null) and keeps its tips paid',
              all(k in sm for k in PROJ_KEYS) and all(sm.get(k) is None for k in PROJ_KEYS)
              and sm.get('tips_paid_cents') == 80000, f'{proj(sm)}')

        # 4.3 pending 185.20 carried in; fund 100 covers part of it; tips 50.
        c, s43 = open_night(lines(B100=1))
        add_tip(s43, 5000)
        so = summ()
        pd43 = pdist(so)
        check('4.3a pending 185.20 in, fund 100, tips 50: projected paid 100 (all of it to the pending, split by '
              'balance 30/40/30), pending left 40.56/54.08/40.56 (old debt less paid, plus tonight 15/20/15), '
              'expected 0',
              c == 201 and so.get('tip_payout_cents') == 23520 and so.get('tips_projected_paid_cents') == 10000
              and so.get('tips_projected_pending_cents') == 13520 and so.get('expected_cash_cents') == 0
              and pd43 == ((3000, 4000, 3000), (4056, 5408, 4056), 10000, 13520), f'{proj(so)} {pd43}')

        # 4.4 the manager, blind count: none of the projection.
        rm = client.get(f'{BASE}/current/summary', headers=HM)
        smm = (rm.get_json() or {}).get('summary', {})
        check('4.4 manager summary while OPEN: no projected keys, no expected cash; tip_payout and the "to pay" '
              'split are still there (the manager pays them)',
              rm.status_code == 200 and not any(k in smm for k in PROJ_KEYS)
              and 'expected_cash_cents' not in smm and 'cash_over_short_cents' not in smm
              and smm.get('tip_payout_cents') == 23520 and dist(smm) == dist(so), f'{rm.status_code} {sorted(smm)}')

        code, j = close([], 10000)
        sm = summ(s43)
        check('4.3b the close matches: PAID_AT_CLOSE == -projected paid per area, OWED_AT_CLOSE = tonight 15/20/15, '
              'stored pending_after 135.20, slip == the projection, over/short 0',
              code == 200 and stored(s43) == (23520, 10000, 18520, 13520)
              and moves(s43) == [('OWED_AT_CLOSE', 1500, 2000, 1500, 5000),
                                 ('PAID_AT_CLOSE', -3000, -4000, -3000, -10000)]
              and bal() == pd43[1] and dist(sm) == (pd43[0], pd43[1]) and sm.get('cash_over_short_cents') == 0,
              f'{code} {j.get("error")} {stored(s43)} {moves(s43)} {bal()} {dist(sm)}')

        # 4.5 the drawer covers everything: same as before the projection.
        c, s45 = open_night(lines(B1000=1, B500=1))
        add_tip(s45, 2000)
        so = summ()
        pd45 = pdist(so)
        check('4.5 fund 1500, pending 135.20, tips 20: projected paid == due 155.20, pending 0, expected '
              '1500 - 155.20 (as before), projected split == the "to pay" split, no area pending',
              c == 201 and so.get('tip_payout_cents') == 15520 and so.get('tips_projected_paid_cents') == 15520
              and so.get('tips_projected_pending_cents') == 0 and so.get('expected_cash_cents') == 150000 - 15520
              and pd45[0] == dist(so)[0] and pd45[1] == (0, 0, 0) and pd45[2] == 15520 and pd45[3] == 0,
              f'{proj(so)} {pd45} {dist(so)}')
        close(lines(B1000=1), 15520)

        # 4.7 the drawer is short of the tips by 40 centavos (below the 50
        # coin): the close counts them as paid (centavos rule), so does the
        # projection.
        c, s47 = open_night(lines(B100=1))
        add_tip(s47, 10040)
        so = summ()
        pd47 = pdist(so)
        ensure_analytics_views(db)
        db.session.expire_all()
        vr = db.session.execute(text(
            "SELECT efectivo_esperado_mxn, propinas_pagadas_cierre_mxn FROM v_bola8_flujo_caja WHERE session_id = :s"),
            {'s': s47}).first()
        check('4.7a fund 100, tips 100.40 (short by 0.40 < coin 0.50): projected paid == due 100.40, pending 0, '
              'expected -0.40, no area pending; view parity (esperado -0.40, pagadas 100.40)',
              c == 201 and so.get('tip_payout_cents') == 10040 and so.get('tips_projected_paid_cents') == 10040
              and so.get('tips_projected_pending_cents') == 0 and so.get('expected_cash_cents') == -40
              and pd47[1] == (0, 0, 0) and pd47[2] == 10040 and pd47[3] == 0
              and vr is not None and vr[0] == Decimal('-0.40') == Decimal(so.get('expected_cash_cents')) / 100
              and vr[1] == Decimal('100.40'), f'{proj(so)} {pd47} view={vr}')
        code, j = close([], 10000)
        sm = summ(s47)
        check('4.7b the close agrees: stored fully paid (10040, 10040, 0, 0), no moves, expected -0.40 as projected',
              code == 200 and stored(s47) == (10040, 10040, 0, 0) and moves(s47) == [] and bal() == (0, 0, 0)
              and sm.get('expected_cash_cents') == -40, f'{code} {j.get("error")} {stored(s47)} {moves(s47)}')

        # 4.8 the close carries tips over only with the count by denomination
        # (switch on AND a currency with bills and coins). Otherwise the close
        # pays everything due, so the open register keeps the old rule:
        # projected paid = due, nothing pending, expected = fund - due.
        def open_flujo(sid):
            ensure_analytics_views(db)
            db.session.expire_all()
            return scalar("SELECT efectivo_esperado_mxn FROM v_bola8_flujo_caja WHERE session_id = :s", s=sid)

        def legacy_night(label):
            c, sid = open_night(legacy_fund=80000)
            add_tip(sid, 98520)
            so = summ()
            vopen = open_flujo(sid)
            r = client.post(f'{BASE}/close', json={'closing_cash_counted_cents': so.get('expected_cash_cents')},
                            headers=HM)
            db.session.expire_all()
            sm = summ(sid)
            check(f'4.8{label} fund 800, card tips 985.20: open expected == fund - due (-185.20), projected paid '
                  '== due, nothing pending, view parity; the legacy close counting that expected -> paid all, '
                  'no debt, over/short 0',
                  c == 201 and so.get('expected_cash_cents') == 80000 - 98520
                  and so.get('tips_projected_paid_cents') == 98520 and so.get('tips_projected_pending_cents') == 0
                  and (so.get('tip_distribution_projected') or {}).get('pending_cents') == 0
                  and vopen == Decimal('-185.20')
                  and r.status_code == 200 and stored(sid) == (98520, 98520, 0, 0) and moves(sid) == []
                  and sm.get('cash_over_short_cents') == 0 and sm.get('expected_cash_cents') == 80000 - 98520
                  and open_flujo(sid) == Decimal('-185.20'),
                  f'{c} {proj(so)} view_open={vopen} close={r.status_code} {stored(sid)} {moves(sid)} '
                  f'{sm.get("cash_over_short_cents")}')

        set_setting('cash.count_by_denomination', 'off')
        try:
            legacy_night('a switch off:')
        finally:
            set_setting('cash.count_by_denomination', 'on')
        from flask import g  # noqa: E402
        # The requests run inside this test's app context, which keeps the
        # venue (and its currency) cached in g: drop it when it changes.
        set_setting('venue.currency', 'XYZ')   # no bill and coin table
        g.pop('_venue', None)
        try:
            legacy_night('b switch on, currency with no bills and coins:')
        finally:
            set_setting('venue.currency', 'MXN')
            g.pop('_venue', None)

    finally:
        db.session.rollback()
        if scalar("SELECT to_regclass('tip_debt_moves')") is not None:
            # The ledger was emptied at the start (parked_moves), so every move
            # here is this test's, owner payments included (session_id NULL).
            db.session.execute(text("DELETE FROM tip_debt_moves"))
        if own_sessions:
            db.session.execute(text("""DELETE FROM cash_count_lines WHERE count_id IN
                (SELECT id FROM cash_counts WHERE session_id = ANY(:s))"""), {'s': own_sessions})
            db.session.execute(text("DELETE FROM cash_counts WHERE session_id = ANY(:s)"), {'s': own_sessions})
            db.session.execute(text("DELETE FROM cash_envelopes WHERE session_id = ANY(:s)"), {'s': own_sessions})
            db.session.execute(text("DELETE FROM cash_entries WHERE session_id = ANY(:s)"), {'s': own_sessions})
            db.session.execute(text("DELETE FROM audit_log WHERE entity_id = ANY(:s)"), {'s': own_sessions})
        if own_tickets:
            db.session.execute(text("DELETE FROM tickets WHERE id = ANY(:t)"), {'t': own_tickets})
        if own_sessions:
            db.session.execute(text("DELETE FROM cash_sessions WHERE id = ANY(:s)"), {'s': own_sessions})
        for m in parked_moves:
            db.session.execute(text(
                f"INSERT INTO tip_debt_moves ({', '.join(MOVE_COLS)}) VALUES ({', '.join(':' + c for c in MOVE_COLS)})"),
                m)
        db.session.execute(text("UPDATE cash_sessions SET status = 'OPEN' WHERE id = ANY(:ids)"), {'ids': parked})
        db.session.execute(text("DELETE FROM audit_log WHERE action LIKE 'TIP_DEBT_%'"))
        db.session.execute(text("UPDATE users SET pin_hash = :p WHERE id = :i"), {'p': old_admin_pin, 'i': adm.id})
        for u in created_users:
            db.session.execute(text("DELETE FROM audit_log WHERE user_id = :u"), {'u': u.id})
            db.session.execute(text("DELETE FROM users WHERE id = :u"), {'u': u.id})
        if old_pct is None:
            db.session.execute(text("DELETE FROM tip_distribution_config WHERE id = 1"))
        else:
            db.session.execute(text("UPDATE tip_distribution_config SET floor_pct = :f, bar_pct = :b, "
                                    "kitchen_pct = :k WHERE id = 1"), {'f': old_pct[0], 'b': old_pct[1], 'k': old_pct[2]})
        db.session.commit()
        restore_setting('cash.count_by_denomination', old_flag)
        restore_setting('venue.currency', old_currency)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
