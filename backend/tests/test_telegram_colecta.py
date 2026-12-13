"""Telegram /colecta (telegram-bot/colecta.py) -- rules and the database insert.

COMMITS test users and pickups and deletes them at the end. Refuses to run
unless DATABASE_URL names a database containing "scratch". Run:

    cd backend && DATABASE_URL=postgresql://.../billar_scratch python -m tests.test_telegram_colecta
"""
import os
import secrets
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / 'telegram-bot'))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.user import User  # noqa: E402
from colecta import (ColectaError, PendingStore, admin_name, build_notes, format_money,  # noqa: E402
                     may_run, parse_amount_cents, parse_command, parse_users, recipients,
                     save_pickup)

passed = failed = 0


def check(label, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}" + (f"  -- {detail}" if detail else ''))
    else:
        failed += 1
        print(f"FAIL  {label}" + (f"  -- {detail}" if detail else ''))


def refused(label, fn, *args):
    try:
        out = fn(*args)
    except ColectaError:
        check(label, True)
    else:
        check(label, False, f'accepted: {out!r}')


TZ = ZoneInfo('America/Mexico_City')
SENT = datetime(2026, 1, 15, 9, 30, tzinfo=TZ)
USERS = {111: 'owner1', 222: 'owner2'}

# ---------- amounts ----------
check('amount: whole', parse_amount_cents('15') == 1500)
check('amount: $ and thousands', parse_amount_cents('$1,234.5') == 123450)
for bad in ('0', '-5', '1,50', '1.234', 'abc', '', '99999999999', '1e3', '12\n'):
    refused(f'amount refused: {bad!r}', parse_amount_cents, bad)

# ---------- time and note ----------
p = parse_command(['10'], SENT, TZ)
check('no time: send time, no note', (p.amount_cents, p.collected_at, p.note, p.back_dated)
      == (1000, SENT, None, False))
p = parse_command(['10', '2', 'turnos'], SENT, TZ)
check('a number in the note is not a time', p.note == '2 turnos' and not p.back_dated)
p = parse_command(['10', '8:00', 'x'], SENT, TZ)
check('H:MM is today', p.collected_at == datetime(2026, 1, 15, 8, 0, tzinfo=TZ)
      and p.back_dated and p.note == 'x')
p = parse_command(['10', 'Ayer', '23:00'], SENT, TZ)
check('Ayer (phone capital)', p.collected_at == datetime(2026, 1, 14, 23, 0, tzinfo=TZ))
p = parse_command(['10', '10/01', '23:00'], SENT, TZ)
check('DD/MM', p.collected_at == datetime(2026, 1, 10, 23, 0, tzinfo=TZ))
p = parse_command(['10', '31/12', '23:00'], datetime(2026, 1, 2, 9, 0, tzinfo=TZ), TZ)
check('DD/MM across new year', p.collected_at == datetime(2025, 12, 31, 23, 0, tzinfo=TZ))
p = parse_command(['10'], SENT.astimezone(ZoneInfo('UTC')), TZ)
check('send time may come in UTC', p.collected_at == SENT)
for label, args in [('no amount', []), ('future', ['10', '23:00']), ('ayer without time', ['10', 'ayer']),
                    ('date without time', ['10', '10/01']), ('hour 25', ['10', '25:00']),
                    ('31/02', ['10', '31/02', '10:00']), ('over 7 days', ['10', '01/01', '10:00']),
                    ('future date', ['10', '16/01', '10:00']), ('am/pm style', ['10', '8:00pm'])]:
    refused(f'refused: {label}', parse_command, args, SENT, TZ)

# ---------- configuration ----------
check('users: empty', parse_users(None) == ({}, []) and parse_users('') == ({}, []))
got = parse_users(' 111:owner1 , bad, 222: owner2,x:y ')
check('users: bad entries reported, good ones kept', got == (USERS, ['bad', 'x:y']), str(got))

# ---------- permission ----------
check('miid: anyone', may_run('miid', 5, 5, '999', USERS))
check('colecta: listed, private', may_run('colecta', 111, 111, '999', USERS))
check('colecta: refused in a group', not may_run('colecta', 111, -100, '999', USERS))
check('colecta: admin chat is not enough', not may_run('colecta', 999, 999, '999', USERS))
check('others: admin user', may_run('daily', 999, 999, '999', USERS))
check('others: inside the admin chat', may_run('daily', 5, 999, '999', USERS))
check('others: listed user', may_run('daily', 111, 111, '999', USERS))
check('others: stranger refused', not may_run('daily', 5, 5, '999', USERS))
check('alerts: the others and the admin chat', recipients(USERS, '999', 111) == [222, 999])
check('alerts: no duplicate', recipients(USERS, '222', 111) == [222])

# ---------- notes and money ----------
check('note: plain', build_notes(parse_command(['10'], SENT, TZ), TZ) == '(Telegram)')
note = build_notes(parse_command(['10', 'ayer', '23:00', 'noche'], SENT, TZ), TZ)
check('note: back-dated', note == 'noche (Telegram, registrada 15/01 09:30)', note)
check('money', format_money(123450) == '$1,234.50' and format_money(5) == '$0.05')

# ---------- pending confirmations ----------
store = PendingStore()
p = parse_command(['10'], SENT, TZ)
token = store.add(111, p, SENT)
refused('confirm: not the asker', store.take, token, 222, SENT)
check('confirm: the asker, once', store.take(token, 111, SENT) == p)
refused('confirm: second press', store.take, token, 111, SENT)
refused('confirm: unknown (bot restarted)', PendingStore().take, token, 111, SENT)
refused('confirm: expired', store.take, store.add(111, p, SENT), 111, SENT + timedelta(minutes=11))

# ---------- wiring (the bot needs the Telegram library, which the backend lacks) ----------
dockerfile = (ROOT / 'telegram-bot' / 'Dockerfile').read_text()
bot_source = (ROOT / 'telegram-bot' / 'bot.py').read_text()
compile(bot_source, 'bot.py', 'exec')
check('the image ships colecta.py', 'colecta.py' in dockerfile)
check('the bot has /colecta and /miid',
      'CommandHandler("colecta"' in bot_source and 'CommandHandler("miid"' in bot_source)
check('edited messages never register', 'filters.UpdateType.MESSAGE' in bot_source)
check('every command goes through the access guard',
      'filters.COMMAND' in bot_source and 'group=-1' in bot_source)

# ---------- database ----------
app = create_app()
app.config['TESTING'] = True
with app.app_context():
    def make_user(username, role, active):
        user = User(username=username, name=f'Test {username}', role=role, is_active=active)
        user.set_password(secrets.token_urlsafe(16))  # throwaway scratch-DB user
        db.session.add(user)
        db.session.commit()
        return user

    made = [make_user('colecta_admin', 'ADMIN', True), make_user('colecta_waiter', 'WAITER', True),
            make_user('colecta_inactive_admin', 'ADMIN', False)]
    ids = [u.id for u in made]
    admin_id = ids[0]

    def count():
        db.session.rollback()
        return db.session.execute(text('SELECT count(*) FROM safe_collections')).scalar()

    try:
        engine = db.engine
        pickup = parse_command(['10', 'ayer', '23:00', 'noche'], SENT, TZ)
        row_id, name = save_pickup(engine, pickup, 'colecta_admin', TZ)
        row = db.session.execute(text('SELECT * FROM safe_collections WHERE id = :i'),
                                 {'i': row_id}).mappings().first()
        check('saved: amount', row['amount_cents'] == 1000)
        check('saved: collector', row['collected_by'] == admin_id and name == 'Test colecta_admin')
        check('saved: time the person typed', row['created_at'] == pickup.collected_at, str(row['created_at']))
        check('saved: note', row['notes'] == 'noche (Telegram, registrada 15/01 09:30)', row['notes'])

        before = count()
        for who in ('colecta_waiter', 'colecta_inactive_admin', 'nobody'):
            refused(f'save refused: {who}', save_pickup, engine, pickup, who, TZ)
            check(f'name refused: {who}', admin_name(engine, who) is None)
        check('refused saves add no row', count() == before)
        check('admin_name', admin_name(engine, 'colecta_admin') == 'Test colecta_admin')

        token_ = create_access_token(identity=admin_id,
                                     additional_claims={'role': 'ADMIN', 'name': 'Test'})
        listed = app.test_client().get('/api/v1/safe?from=2026-01-14&to=2026-01-14',
                                       headers={'Authorization': 'Bearer ' + token_})
        check('the Colectas page lists it on that day',
              listed.status_code == 200 and any(r['id'] == row_id for r in listed.get_json()),
              str(listed.status_code))
    finally:
        db.session.rollback()
        for user_id in ids:
            db.session.execute(text('DELETE FROM safe_collections WHERE collected_by = :i'), {'i': user_id})
            db.session.execute(text('DELETE FROM users WHERE id = :i'), {'i': user_id})
        db.session.commit()

print(f'\n{passed} passed, {failed} failed')
sys.exit(1 if failed else 0)
