"""Telegram /colecta (telegram-bot/colecta.py) -- rules and the database insert.

COMMITS test users and pickups and deletes them at the end. Refuses to run
unless DATABASE_URL names a database containing "scratch". Run:

    cd backend && DATABASE_URL=postgresql://.../billar_scratch python -m tests.test_telegram_colecta
"""
import os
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

from colecta import (ColectaError, PendingStore, build_notes, format_money,  # noqa: E402
                     may_run, parse_amount_cents, parse_command, parse_users, recipients)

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


print(f'\n{passed} passed, {failed} failed')
sys.exit(1 if failed else 0)
