#!/usr/bin/env python3
"""Pruebas de licadmin (base de datos y operaciones): python3 scripts/license/test_licadmin_service.py"""
import base64
import importlib.util
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, HERE)
spec = importlib.util.spec_from_file_location(
    'license_core', os.path.join(ROOT, 'backend', 'app', 'services', 'license_core.py'))
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

with open(os.path.join(ROOT, 'backend', 'tests', 'fixtures', 'license_test_vectors.json')) as f:
    V = json.load(f)
TEST_PUB = V['test_public_key_b64']
TEST_PRIV = V['test_private_key_b64']
UID1 = '11111111-1111-1111-1111-111111111111'
UID2 = '22222222-2222-2222-2222-222222222222'

failures = 0


def check(name, cond, detail=''):
    global failures
    print(('PASS' if cond else 'FAIL') + ' ' + name + ('' if cond else f' {detail}'))
    if not cond:
        failures += 1


tmp = tempfile.mkdtemp(prefix='licadmin-test-')
keydir = os.path.join(tmp, 'keys')
os.makedirs(keydir, mode=0o700)
KEY = os.path.join(keydir, 'private.pem')
pem = Ed25519PrivateKey.from_private_bytes(base64.b64decode(TEST_PRIV)).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
fd = os.open(KEY, os.O_WRONLY | os.O_CREAT, 0o600)
with os.fdopen(fd, 'wb') as fh:
    fh.write(pem)


def write_pubkeys(name, keys):
    path = os.path.join(tmp, name)
    with open(path, 'w') as fh:
        fh.write(f'PUBLIC_KEYS: list[str] = {keys!r}\n')
    return path


def write_docker(name, ok):
    path = os.path.join(tmp, name)
    with open(path, 'w') as fh:
        fh.write('#!/bin/sh\n' + ('exit 0\n' if ok else 'echo no login >&2\nexit 1\n'))
    os.chmod(path, 0o755)
    return path


GOOD_PUBKEYS = write_pubkeys('license_key.py', [TEST_PUB])
OTHER_PUB = base64.b64encode(Ed25519PrivateKey.generate().public_key().public_bytes(
    serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
BAD_PUBKEYS = write_pubkeys('other_key.py', [OTHER_PUB])
DOCKER_OK = write_docker('docker-ok', True)
DOCKER_BAD = write_docker('docker-bad', False)

os.environ.update({
    'BILLAR_LICENSE_KEY': KEY, 'BILLAR_LICENSE_TODAY': '2027-01-10',
    'BILLAR_LICENSE_PUBLIC_KEYS_FILE': GOOD_PUBKEYS, 'BILLAR_LICENSE_DOCKER': DOCKER_OK,
    'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
    'GIT_COMMITTER_EMAIL': 't@t',
})
os.environ.pop('BILLAR_LICENSE_TEST_FAIL_SIGN', None)

from licadmin import store, service  # noqa: E402
from licadmin.service import Fail  # noqa: E402


def newdb():
    folder = tempfile.mkdtemp(prefix='db-', dir=tmp)
    path = os.path.join(folder, 'licenses.db')
    os.environ['BILLAR_LICENSE_DB'] = path
    return store.open_db(path), folder, path


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except Fail:
        return True
    return False


def tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


# 1.1
conn, folder, path = newdb()
check('1.1 three tables', {'bars', 'payments', 'licenses'} <= tables(conn), tables(conn))
service.add_bar(conn, 'b1', 'Bar Uno', UID1)
conn.close()
conn = store.open_db(path)
check('1.1 data kept on reopen', conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 1)
check('1.1 foreign keys on', conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1)
check('1.1 db_path honours env', store.db_path() == path)

# 1.2
folder = tempfile.mkdtemp(prefix='imp-', dir=tmp)
path = os.path.join(folder, 'licenses.db')
reg = {'bars': {'old': {
    'name': 'Bar Viejo', 'install_id': UID1, 'perpetual': False, 'paid_until': '2027-02-09', 'plan': 'standard',
    'payments': [{'date': '2027-01-10', 'months': 1, 'method': 'cash', 'note': 'x', 'paid_until_after': '2027-02-09'}],
    'licenses': [{'license_id': 'lic1', 'issued_at': '2027-01-10T00:00:00Z', 'paid_until': '2027-02-09', 'code': 'BPL1.x.y'}],
}}}
with open(os.path.join(folder, 'registry.json'), 'w') as fh:
    json.dump(reg, fh)
conn = store.open_db(path)
counts = [conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in ('bars', 'payments', 'licenses')]
check('1.2 imported rows', counts == [1, 1, 1], counts)
check('1.2 renamed', os.path.exists(os.path.join(folder, 'registry.json.imported'))
      and not os.path.exists(os.path.join(folder, 'registry.json')))
conn.close()
with open(os.path.join(folder, 'registry.json'), 'w') as fh:
    json.dump({'bars': {}}, fh)
conn = store.open_db(path)
check('1.2 existing db not re-imported', conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 1
      and os.path.exists(os.path.join(folder, 'registry.json')))

# 1.3
conn, folder, path = newdb()
service.add_bar(conn, 'b1', 'Bar Uno', UID1)
res = service.pay_and_issue(conn, 'b1', months=1, method='cash', amount_cents=150000)
lic = res['license']
check('1.3 paid_until', lic and lic['paid_until'] == '2027-02-09', res)
payload = core.parse_and_verify(lic['code'], [TEST_PUB]) if lic else {}
check('1.3 payload', payload.get('bar_id') == 'b1' and payload.get('install_id') == UID1
      and payload.get('paid_until') == '2027-02-09', payload)
check('1.3 payment amount', res['payment']['amount_cents'] == 150000)
res = service.pay_and_issue(conn, 'b1', months=1, method='transfer')
check('1.3 early second payment', res['license'] and res['license']['paid_until'] == '2027-03-09', res)

# 1.4
conn, folder, path = newdb()
service.add_bar(conn, 'p1', 'Perpetuo', UID1, perpetual=True)
out = service.issue_code(conn, 'p1')
check('1.4 perpetual code', out['paid_until'] is None)
check('1.4 payment refused', raises(service.register_payment, conn, 'p1', months=1, method='cash'))

# 1.5
conn, folder, path = newdb()
spec_bars = [('locked', '2026-10-01'), ('ro', '2026-12-10'), ('grace', '2027-01-05'),
             ('warn', '2027-01-15'), ('ok2', '2027-09-30'), ('ok1', '2027-06-30')]
for n, (bid, pu) in enumerate(spec_bars):
    service.add_bar(conn, bid, bid, UID1)
    conn.execute('UPDATE bars SET paid_until=? WHERE id=?', (pu, bid))
    conn.execute('INSERT INTO licenses(license_id,bar_id,issued_at,paid_until,code) VALUES(?,?,?,?,?)',
                 (f'l{n}', bid, '2027-01-01T00:00:00Z', pu, 'c'))
service.add_bar(conn, 'perp', 'perp', UID1, perpetual=True)
service.issue_code(conn, 'perp')
service.add_bar(conn, 'nolic', 'nolic', UID1)
service.add_bar(conn, 'gone', 'gone', UID1)
service.set_archived(conn, 'gone', True)
conn.commit()
rows = service.list_bars(conn)
check('1.5 order', [r['id'] for r in rows] == ['locked', 'ro', 'grace', 'warn', 'nolic', 'ok1', 'ok2', 'perp'],
      [r['id'] for r in rows])
st = {r['id']: r['stage'] for r in rows}
check('1.5 stages', (st['locked'], st['ro'], st['grace'], st['warn'], st['nolic'], st['ok1'], st['perp'])
      == ('locked', 'read_only', 'grace', 'warning', 'none', 'ok', 'ok'), st)
check('1.5 labels', {r['id']: r['stage_label'] for r in rows}['nolic'] == 'sin licencia')
check('1.5 archived hidden', 'gone' not in st)
check('1.5 archived shown', 'gone' in [r['id'] for r in service.list_bars(conn, include_archived=True)])

# 1.6
check('1.6 amounts', [service.parse_amount(x) for x in ('1500', '1,500', '$1,500.50', '')]
      == [150000, 150000, 150050, None])
check('1.6 bad', raises(service.parse_amount, 'abc') and raises(service.parse_amount, '-5'))

# 1.7
conn, folder, path = newdb()
service.add_bar(conn, 'b1', 'Bar Uno', UID1)
os.environ['BILLAR_LICENSE_TEST_FAIL_SIGN'] = '1'
res = service.pay_and_issue(conn, 'b1', months=1, method='cash')
del os.environ['BILLAR_LICENSE_TEST_FAIL_SIGN']
check('1.7 no license, error set', res['license'] is None and res['sign_error'])
check('1.7 payment saved', conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 1)
check('1.7 needs_code', service.get_bar(conn, 'b1')['needs_code'] is True)
service.issue_code(conn, 'b1')
check('1.7 cleared by issue_code', service.get_bar(conn, 'b1')['needs_code'] is False)

# 1.8
conn, folder, path = newdb()
service.add_bar(conn, 'b1', 'Bar Uno', UID1)
os.environ['BILLAR_LICENSE_PUBLIC_KEYS_FILE'] = BAD_PUBKEYS
res = service.pay_and_issue(conn, 'b1', months=1, method='cash')
os.environ['BILLAR_LICENSE_PUBLIC_KEYS_FILE'] = GOOD_PUBKEYS
check('1.8 wrong key', res['license'] is None and 'llave' in (res['sign_error'] or '')
      and conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 1
      and conn.execute('SELECT COUNT(*) FROM licenses').fetchone()[0] == 0, res)

# 1.9
conn, folder, path = newdb()
service.add_bar(conn, 'b1', 'Bar Uno', UID1)
lid = service.pay_and_issue(conn, 'b1', months=1, method='cash')['license']['license_id']
check('1.9 publish ok', service.publish_license(conn, lid) is True
      and conn.execute('SELECT published_at FROM licenses').fetchone()[0])
os.environ['BILLAR_LICENSE_DOCKER'] = DOCKER_BAD
conn.execute('UPDATE licenses SET published_at=NULL')
conn.commit()
ok = service.publish_license(conn, lid)
os.environ['BILLAR_LICENSE_DOCKER'] = DOCKER_OK
row = conn.execute('SELECT * FROM licenses').fetchone()
check('1.9 publish fails', ok is False and row['publish_error'] and not row['published_at'] and row['code'])
os.environ['BILLAR_LICENSE_DOCKER'] = os.path.join(tmp, 'no-such-docker')
check('1.9 docker missing', service.publish_license(conn, lid) is False)
os.environ['BILLAR_LICENSE_DOCKER'] = DOCKER_OK

# 1.10
export = os.path.join(folder, 'registry-export.json')
check('1.10 export exists', os.path.exists(export))
text = open(export).read() if os.path.exists(export) else ''
data = json.loads(text or '{}')
check('1.10 lists bar', 'b1' in text and data)
check('1.10 no private key', 'PRIVATE' not in text and TEST_PRIV not in text
      and base64.b64encode(pem).decode() not in text)

# 1.11
u = service.whatsapp_url('33 1234 5678', 'Bar Uno', 'BPL1.abc', '2027-02-09')
check('1.11 url', u and u.startswith('https://wa.me/523312345678?text='), u)
check('1.11 plus 52', service.whatsapp_url('+52 33 1234 5678', 'Bar Uno', 'BPL1.abc', '2027-02-09')
      .startswith('https://wa.me/523312345678?text='))
check('1.11 short', service.whatsapp_url('123', 'b', 'c', None) is None)
check('1.11 text', 'sin%20vencimiento' in service.whatsapp_url('3312345678', 'b', 'c', None))

# 1.12
conn, folder, path = newdb()
service.add_bar(conn, 'b1', 'Bar Uno', UID1)
service.pay_and_issue(conn, 'b1', months=1, method='cash')
service.set_archived(conn, 'b1', True)
check('1.12 archived refuses', raises(service.pay_and_issue, conn, 'b1', months=1, method='cash')
      and raises(service.issue_code, conn, 'b1') and raises(service.register_payment, conn, 'b1', months=1, method='cash'))
service.set_archived(conn, 'b1', False)
check('1.12 unarchived works', service.pay_and_issue(conn, 'b1', months=1, method='cash')['license'] is not None)

# edit_bar perpetual off
service.add_bar(conn, 'p1', 'Perp', UID1, perpetual=True)
service.edit_bar(conn, 'p1', name='Perp', contact_name='', phone='', notes='', plan_id=None, perpetual=False)
check('1.12b perpetual off, no payments', raises(service.issue_code, conn, 'p1'))

# 1.13
conn, folder, path = newdb()
service.add_bar(conn, 'b1', 'Bar Uno', UID1)
service.register_payment(conn, 'b1', months=1, method='cash', nonce='n1')
service.register_payment(conn, 'b1', months=1, method='cash', nonce='n1')
check('1.13 nonce', conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 1)

# 1.14
work = tempfile.mkdtemp(prefix='bk-', dir=tmp)
remote = os.path.join(work, 'remote.git')
local = os.path.join(work, 'local')
subprocess.run(['git', 'init', '--bare', '-q', remote], check=True)
subprocess.run(['git', 'init', '-q', '-b', 'main', local], check=True)
subprocess.run(['git', '-C', local, 'remote', 'add', 'origin', remote], check=True)
subprocess.run(['git', '-C', local, 'config', 'push.autoSetupRemote', 'true'], check=True)
path = os.path.join(local, 'licenses.db')
os.environ['BILLAR_LICENSE_DB'] = path
conn = store.open_db(path)
service.add_bar(conn, 'b1', 'Bar Uno', UID1)
check('1.14 dirty before', service.backup_status(local) == 'dirty')
ok, out = service.backup(local)
check('1.14 backup ok', ok, out)
log = subprocess.run(['git', '--git-dir', remote, 'log', 'main', '--format=%s'], capture_output=True, text=True).stdout
check('1.14 remote has commit', 'Licencias: respaldo' in log, log)
check('1.14 clean after', service.backup_status(local) == 'clean')
ok2, _ = service.backup(local)
check('1.14 nothing to commit is ok', ok2)
check('1.14 no-git', service.backup_status(tempfile.mkdtemp(prefix='nogit-', dir=tmp)) == 'no-git')


# ---- fix round 1
def guard(name, fn):
    try:
        fn()
    except Exception as exc:  # a test must report, not crash
        check(name, False, f'raised {type(exc).__name__}: {exc}')


# F1 failed import is retried
def f1():
    folder = tempfile.mkdtemp(prefix='f1-', dir=tmp)
    path = os.path.join(folder, 'licenses.db')
    bad = json.loads(json.dumps(reg))
    del bad['bars']['old']['payments'][0]['paid_until_after']
    rp = os.path.join(folder, 'registry.json')
    with open(rp, 'w') as fh:
        json.dump(bad, fh)
    failed = False
    try:
        store.open_db(path)
    except Exception:
        failed = True
    check('F1 bad import raises', failed)
    check('F1 no db left, registry kept', not os.path.exists(path) and os.path.exists(rp)
          and not os.path.exists(rp + '.imported'))
    with open(rp, 'w') as fh:
        json.dump(reg, fh)
    c = store.open_db(path)
    check('F1 retry imports', c.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 1)
guard('F1', f1)


# F2 garbage key
def f2():
    conn, folder, path = newdb()
    service.add_bar(conn, 'b1', 'Bar Uno', UID1)
    bad = os.path.join(keydir, 'garbage.pem')
    fd = os.open(bad, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, 'wb') as fh:
        fh.write(b'-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----\n')
    os.environ['BILLAR_LICENSE_KEY'] = bad
    try:
        res = service.pay_and_issue(conn, 'b1', months=1, method='cash')
    finally:
        os.environ['BILLAR_LICENSE_KEY'] = KEY
    check('F2 garbage key', res['license'] is None and res['sign_error']
          and conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 1, res)
    check('F2 no key material in message', 'not a key' not in (res['sign_error'] or ''))
guard('F2', f2)


# F3 failed push stays dirty
def f3():
    work = tempfile.mkdtemp(prefix='f3-', dir=tmp)
    remote = os.path.join(work, 'remote.git')
    local = os.path.join(work, 'local')
    subprocess.run(['git', 'init', '--bare', '-q', remote], check=True)
    subprocess.run(['git', 'init', '-q', '-b', 'main', local], check=True)
    subprocess.run(['git', '-C', local, 'remote', 'add', 'origin', remote], check=True)
    subprocess.run(['git', '-C', local, 'config', 'push.autoSetupRemote', 'true'], check=True)
    path = os.path.join(local, 'licenses.db')
    os.environ['BILLAR_LICENSE_DB'] = path
    conn = store.open_db(path)
    service.add_bar(conn, 'b1', 'Bar Uno', UID1)
    check('F3 first backup ok', service.backup(local)[0])
    service.add_bar(conn, 'b2', 'Bar Dos', UID1)
    subprocess.run(['rm', '-rf', remote], check=True)
    ok, out = service.backup(local)
    check('F3 push fails', ok is False, out)
    check('F3 dirty after failed push', service.backup_status(local) == 'dirty')
    # no upstream at all
    local2 = os.path.join(work, 'local2')
    subprocess.run(['git', 'init', '-q', '-b', 'main', local2], check=True)
    open(os.path.join(local2, 'licenses.db'), 'w').write('x')
    service.backup(local2)
    check('F3 no upstream is dirty', service.backup_status(local2) == 'dirty')
guard('F3', f3)


# F4 empty POS key list
def f4():
    conn, folder, path = newdb()
    service.add_bar(conn, 'b1', 'Bar Uno', UID1)
    service.register_payment(conn, 'b1', months=1, method='cash')
    os.environ['BILLAR_LICENSE_PUBLIC_KEYS_FILE'] = write_pubkeys('empty_key.py', [])
    try:
        got = raises(service.issue_code, conn, 'b1')
    finally:
        os.environ['BILLAR_LICENSE_PUBLIC_KEYS_FILE'] = GOOD_PUBKEYS
    check('F4 empty keys refuses', got and conn.execute('SELECT COUNT(*) FROM licenses').fetchone()[0] == 0)
guard('F4', f4)


# F5 nonce scoped to bar, repeat returns same license
def f5():
    conn, folder, path = newdb()
    service.add_bar(conn, 'b1', 'Bar Uno', UID1)
    service.add_bar(conn, 'b2', 'Bar Dos', UID2)
    r1 = service.pay_and_issue(conn, 'b1', months=1, method='cash', nonce='n1')
    r2 = service.pay_and_issue(conn, 'b1', months=1, method='cash', nonce='n1')
    check('F5 one payment one license', conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 1
          and conn.execute('SELECT COUNT(*) FROM licenses').fetchone()[0] == 1)
    check('F5 same license returned', r1['license'] and r2['license']
          and r1['license']['license_id'] == r2['license']['license_id'], r2)
    check('F5 same payment id', r1['payment']['id'] == r2['payment']['id'])
    service.pay_and_issue(conn, 'b2', months=1, method='cash', nonce='n1')
    check('F5 same nonce other bar', conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 2)
    # concurrent duplicate: insert hits the unique key after the pre-check passed
    real = service.register_payment
    row = conn.execute('SELECT * FROM payments WHERE bar_id=?', ('b1',)).fetchone()
    orig_get = conn.execute
    class Proxy:
        def __init__(self, c):
            self.c = c
            self.hide = True
        def execute(self, sql, *a):
            if self.hide and sql.startswith('SELECT * FROM payments WHERE bar_id=? AND nonce=?'):
                self.hide = False
                return self.c.execute('SELECT * FROM payments WHERE 0')
            return self.c.execute(sql, *a)
        def commit(self):
            return self.c.commit()
        def rollback(self):
            return self.c.rollback()
    r3 = service.pay_and_issue(Proxy(conn), 'b1', months=1, method='cash', nonce='n1')
    check('F5 concurrent duplicate handled', r3['payment']['id'] == row['id']
          and conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 2, r3)
    # repeat with no license: needs_code, no signing
    os.environ['BILLAR_LICENSE_TEST_FAIL_SIGN'] = '1'
    service.add_bar(conn, 'b3', 'Bar Tres', UID1)
    service.pay_and_issue(conn, 'b3', months=1, method='cash', nonce='z')
    del os.environ['BILLAR_LICENSE_TEST_FAIL_SIGN']
    r4 = service.pay_and_issue(conn, 'b3', months=1, method='cash', nonce='z')
    check('F5 repeat without license', r4['license'] is None
          and conn.execute('SELECT COUNT(*) FROM licenses WHERE bar_id=?', ('b3',)).fetchone()[0] == 0, r4)
guard('F5', f5)


# F6 amount must be int cents
def f6():
    conn, folder, path = newdb()
    service.add_bar(conn, 'b1', 'Bar Uno', UID1)
    bad = [1500.5, '1500', True]
    check('F6 non-int amount refused', all(raises(service.register_payment, conn, 'b1', months=1, method='cash',
                                                  amount_cents=a) for a in bad))
    check('F6 nothing saved', conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 0)
guard('F6', f6)

# fix round 1: bar id rules
conn, folder, path = newdb()
for bad in ('nuevo', 'a/b', 'El Cometa', '', ' NUEVO '):
    check(f'1.x id {bad!r} rejected', raises(service.add_bar, conn, bad, 'X', UID1))
check('1.x nothing created by bad ids', conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 0)
try:
    service.add_bar(conn, 'a/b', 'X', UID1)
except Fail as exc:
    check('1.x message has example', 'elcometa' in str(exc), str(exc))
check('1.x id normalised', service.add_bar(conn, ' ElCometa ', 'X', UID1)['id'] == 'elcometa')
check('1.x id with dash/underscore ok', service.add_bar(conn, 'bar_1-x', 'Y', UID2)['id'] == 'bar_1-x')
conn.close()


# Task 4: export failure is recorded, not silent
conn, folder, path = newdb()
check('4.x no export error at start', service.last_export_error() is None)
os.makedirs(os.path.join(folder, 'registry-export.json'))  # un directorio estorba al export
service.add_bar(conn, 'e1', 'Bar Export', UID1)
check('4.x bar saved despite export failure', conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 1)
err = service.last_export_error()
check('4.x export error recorded', err is not None and 'registry-export.json' in err, err)
os.rmdir(os.path.join(folder, 'registry-export.json'))
service.set_archived(conn, 'e1', False)
check('4.x export error cleared by next success', service.last_export_error() is None)
real_export = service._export
service._export = lambda c: (_ for _ in ()).throw(ValueError('boom'))
try:
    service.set_archived(conn, 'e1', True)
finally:
    service._export = real_export
check('4.x non-OSError recorded too', 'boom' in (service.last_export_error() or ''), service.last_export_error())
service.set_archived(conn, 'e1', False)
check('4.x cleared again', service.last_export_error() is None)
conn.close()


# fix round 1: bounds
conn, folder, path = newdb()
service.add_bar(conn, 'bn', 'Bar Bound', UID1)
for m in (0, -1, 37, 100000):
    check(f'F3 months {m} rejected', raises(service.register_payment, conn, 'bn', months=m, method='cash'))
check('F3 amount over cap rejected', raises(service.register_payment, conn, 'bn', months=1, method='cash', amount_cents=1_000_000_001))
check('F3 parse_amount huge rejected', raises(service.parse_amount, '99999999999999999999'))
check('F3 nothing saved', conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 0)
check('F3 edges accepted', service.register_payment(conn, 'bn', months=36, method='cash', amount_cents=1_000_000_000)['months'] == 36)
conn.close()


# ---- final review: publish under the wrong install id
def w1():
    conn, folder, path = newdb()
    logf = os.path.join(tmp, 'w1-docker.log')
    dlog = os.path.join(tmp, 'w1-docker')
    with open(dlog, 'w') as fh:
        fh.write(f'#!/bin/sh\necho call >> "{logf}"\nexit 0\n')
    os.chmod(dlog, 0o755)
    os.environ['BILLAR_LICENSE_DOCKER'] = dlog
    try:
        service.add_bar(conn, 'w1', 'Bar W1', UID1)
        lid = service.pay_and_issue(conn, 'w1', months=1, method='cash')['license']['license_id']
        service.set_install(conn, 'w1', UID2)
        check('W1 needs_code after install change', service.get_bar(conn, 'w1')['needs_code'] is True)
        check('W1 list flags the bar', [b for b in service.list_bars(conn) if b['id'] == 'w1'][0]['needs_code'] is True)
        ok = service.publish_license(conn, lid)
        row = conn.execute('SELECT * FROM licenses WHERE license_id=?', (lid,)).fetchone()
        check('W1 publish refused, docker not called, Spanish message',
              ok is False and not os.path.exists(logf) and not row['published_at']
              and 'otro install ID' in (row['publish_error'] or ''), (ok, row['publish_error']))
        lic = service.issue_code(conn, 'w1')
        check('W1 needs_code cleared by issue_code', service.get_bar(conn, 'w1')['needs_code'] is False)
        check('W1 publish ok with the new code', service.publish_license(conn, lic['license_id']) is True
              and os.path.exists(logf))
    finally:
        os.environ['BILLAR_LICENSE_DOCKER'] = DOCKER_OK
guard('W1', w1)


# ---- final review: git must never hang backup
def w2():
    work = tempfile.mkdtemp(prefix='w2-', dir=tmp)
    local = os.path.join(work, 'local')
    subprocess.run(['git', 'init', '-q', '-b', 'main', local], check=True)
    open(os.path.join(local, 'licenses.db'), 'w').write('x')
    fakebin = os.path.join(work, 'bin')
    os.makedirs(fakebin)
    fake = os.path.join(fakebin, 'git')
    with open(fake, 'w') as fh:
        fh.write('#!/bin/sh\nsleep 5\n')
    os.chmod(fake, 0o755)
    old_path, old_t = os.environ['PATH'], (service.GIT_TIMEOUT, service.GIT_PUSH_TIMEOUT)
    service.GIT_TIMEOUT = service.GIT_PUSH_TIMEOUT = 0.5
    os.environ['PATH'] = fakebin + os.pathsep + old_path
    import time
    try:
        t0 = time.time()
        try:
            ok, out = service.backup(local)
            raised = False
        except Exception as exc:
            ok, out, raised = None, repr(exc), True
        st = None
        try:
            st = service.backup_status(local)
        except Exception as exc:
            st = repr(exc)
        elapsed = time.time() - t0
    finally:
        os.environ['PATH'] = old_path
        service.GIT_TIMEOUT, service.GIT_PUSH_TIMEOUT = old_t
    check('W2 backup returns False with message, no raise, quickly',
          not raised and ok is False and out and elapsed < 4, (ok, out, elapsed))
    check('W2 backup_status reports error state without raising', st in ('no-git', 'dirty', 'error'), st)
guard('W2', w2)


# ---------------------------------------------------------------- task 6: plans
def t6():
    # 6.1 schema upgrade of a database made before plans
    folder = tempfile.mkdtemp(prefix='old-', dir=tmp)
    old = os.path.join(folder, 'licenses.db')
    raw = sqlite3.connect(old)
    raw.executescript("""
    CREATE TABLE bars (id TEXT PRIMARY KEY, name TEXT NOT NULL, contact_name TEXT NOT NULL DEFAULT '',
      phone TEXT NOT NULL DEFAULT '', install_id TEXT NOT NULL, plan TEXT NOT NULL DEFAULT 'standard',
      perpetual INTEGER NOT NULL DEFAULT 0, paid_until TEXT, notes TEXT NOT NULL DEFAULT '',
      archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
    CREATE TABLE payments (id INTEGER PRIMARY KEY, bar_id TEXT NOT NULL REFERENCES bars(id), date TEXT NOT NULL,
      months INTEGER NOT NULL, method TEXT NOT NULL, amount_cents INTEGER, note TEXT NOT NULL DEFAULT '',
      paid_until_after TEXT NOT NULL, nonce TEXT, created_at TEXT NOT NULL, UNIQUE (bar_id, nonce));
    CREATE TABLE licenses (license_id TEXT PRIMARY KEY, bar_id TEXT NOT NULL REFERENCES bars(id),
      issued_at TEXT NOT NULL, paid_until TEXT, code TEXT NOT NULL, published_at TEXT, publish_error TEXT);
    INSERT INTO bars(id,name,install_id,created_at) VALUES('old','Viejo','%s','2026-01-01T00:00:00Z');
    INSERT INTO payments(bar_id,date,months,method,paid_until_after,created_at)
      VALUES('old','2026-01-01',1,'cash','2026-01-31','2026-01-01T00:00:00Z');
    """ % UID1)
    raw.commit()
    raw.close()
    conn = store.open_db(old)
    bcols = {r[1] for r in conn.execute('PRAGMA table_info(bars)')}
    pcols = {r[1] for r in conn.execute('PRAGMA table_info(payments)')}
    check('6.1 upgrade adds columns and table', 'plan_id' in bcols and {'plan_id', 'plan_name'} <= pcols
          and 'plans' in tables(conn), (bcols, pcols))
    check('6.1 upgrade keeps data', conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 1
          and conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 1)
    conn.close()
    conn = store.open_db(old)
    check('6.1 reopen after upgrade ok', conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 1)

    # 6.2 plan rules
    conn, folder, path = newdb()
    p = service.add_plan(conn, '  Mensual ', 1, 150000)
    check('6.2 add plan', p['name'] == 'Mensual' and p['months'] == 1 and p['price_cents'] == 150000
          and p['active'] and not p['in_use'], p)
    check('6.2 duplicate name refused', raises(service.add_plan, conn, 'Mensual', 2, 1)
          and raises(service.add_plan, conn, ' Mensual', 2, 1))
    check('6.2 months 0 and 37 refused', raises(service.add_plan, conn, 'A', 0, 1) and raises(service.add_plan, conn, 'A', 37, 1))
    check('6.2 negative price, too big, non-int refused',
          raises(service.add_plan, conn, 'A', 1, -1) and raises(service.add_plan, conn, 'A', 1, 1_000_000_001)
          and raises(service.add_plan, conn, 'A', 1, 1.5) and raises(service.add_plan, conn, 'A', True, 1))
    check('6.2 empty and long name refused', raises(service.add_plan, conn, '  ', 1, 1)
          and raises(service.add_plan, conn, 'x' * 41, 1, 1))
    check('6.2 edges accepted', service.add_plan(conn, 'x' * 40, 36, 0)['months'] == 36
          and service.add_plan(conn, 'Caro', 1, 1_000_000_000)['price_cents'] == 1_000_000_000)
    e = service.edit_plan(conn, p['id'], name='Mes', months=2, price_cents=200000)
    check('6.2 edit plan', e['name'] == 'Mes' and e['months'] == 2 and e['price_cents'] == 200000, e)
    check('6.2 edit same name ok, other name taken refused',
          service.edit_plan(conn, p['id'], name='Mes', months=2, price_cents=1)['price_cents'] == 1
          and raises(service.edit_plan, conn, p['id'], name='Caro', months=1, price_cents=1)
          and raises(service.edit_plan, conn, p['id'], name='Mes', months=40, price_cents=1)
          and raises(service.edit_plan, conn, 9999, name='Z', months=1, price_cents=1))
    service.add_bar(conn, 'b1', 'Bar Uno', UID1, plan_id=p['id'])
    check('6.2 in_use after a bar uses it', [x for x in service.list_plans(conn) if x['id'] == p['id']][0]['in_use'])
    d = service.set_plan_active(conn, p['id'], False)
    check('6.2 plan in use can be deactivated', d['active'] is False and d['in_use'] is True, d)
    check('6.2 inactive hidden by default, shown on request',
          p['id'] not in [x['id'] for x in service.list_plans(conn)]
          and p['id'] in [x['id'] for x in service.list_plans(conn, include_inactive=True)])
    check('6.2 no delete function', not any(hasattr(service, n) for n in ('delete_plan', 'remove_plan')))
    check('6.2 new bar with inactive plan refused', raises(service.add_bar, conn, 'b2', 'Dos', UID2, plan_id=p['id']))
    check('6.2 bar with unknown plan refused', raises(service.add_bar, conn, 'b3', 'Tres', UID2, plan_id=9999))
    check('6.2 edit keeps its own inactive plan', service.edit_bar(
        conn, 'b1', name='Bar Uno', contact_name='', phone='', notes='', plan_id=p['id'], perpetual=False
    )['plan_id'] == p['id'])
    service.set_plan_active(conn, p['id'], True)
    exp = json.load(open(os.path.join(folder, 'registry-export.json')))
    check('6.2 export has plans', [x['name'] for x in exp['plans']].count('Mes') == 1, exp.keys())

    # 6.3 payments from the plan
    conn, folder, path = newdb()
    anual = service.add_plan(conn, 'Anual', 12, 1500000)
    service.add_bar(conn, 'b1', 'Bar Uno', UID1, plan_id=anual['id'])
    check('6.3 get_bar and list_bars carry plan', service.get_bar(conn, 'b1')['plan_name'] == 'Anual'
          and service.list_bars(conn)[0]['plan_id'] == anual['id'] and service.list_bars(conn)[0]['plan_name'] == 'Anual')
    res = service.pay_and_issue(conn, 'b1', method='cash')
    pay = res['payment']
    check('6.3 paid_until +12 months, amount, plan stored',
          service.get_bar(conn, 'b1')['paid_until'] == '2028-01-09' and pay['months'] == 12
          and pay['amount_cents'] == 1500000 and pay['plan_name'] == 'Anual' and pay['plan_id'] == anual['id'], pay)
    payload = core.parse_and_verify(res['license']['code'], [TEST_PUB])
    check('6.3 code payload plan is plan name', payload['plan'] == 'Anual', payload)
    r2 = service.pay_and_issue(conn, 'b1', quantity=2, method='cash')
    check('6.3 quantity 2 -> 24 months, double price', r2['payment']['months'] == 24
          and r2['payment']['amount_cents'] == 3000000, r2['payment'])
    conn, folder, path = newdb()
    anual = service.add_plan(conn, 'Anual', 12, 1500000)
    service.add_bar(conn, 'b1', 'Bar Uno', UID1, plan_id=anual['id'])
    check('6.3 quantity 4 refused (48 > 36)', raises(service.pay_and_issue, conn, 'b1', quantity=4, method='cash')
          and conn.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 0)
    check('6.3 quantity 0 or non-int refused', raises(service.pay_and_issue, conn, 'b1', quantity=0, method='cash')
          and raises(service.pay_and_issue, conn, 'b1', quantity=True, method='cash'))
    r3 = service.pay_and_issue(conn, 'b1', method='cash', amount_cents=1200000)
    check('6.3 explicit amount overrides', r3['payment']['amount_cents'] == 1200000)
    men = service.add_plan(conn, 'Mensual', 1, 150000)
    r4 = service.pay_and_issue(conn, 'b1', plan_id=men['id'], quantity=3, method='card')
    check('6.3 other plan chosen at payment', r4['payment']['months'] == 3 and r4['payment']['plan_name'] == 'Mensual'
          and r4['payment']['amount_cents'] == 450000
          and core.parse_and_verify(r4['license']['code'], [TEST_PUB])['plan'] == 'Mensual', r4['payment'])
    r5 = service.pay_and_issue(conn, 'b1', months=2, method='cash')
    check('6.3 explicit months without plan: no plan, no amount', r5['payment']['months'] == 2
          and r5['payment']['plan_id'] is None and r5['payment']['amount_cents'] is None, r5['payment'])
    check('6.3 unknown plan refused', raises(service.pay_and_issue, conn, 'b1', plan_id=9999, method='cash'))

    # 6.4 no plan, no months
    service.add_bar(conn, 'np', 'Sin Plan', UID2)
    try:
        service.pay_and_issue(conn, 'np', method='cash')
        msg = ''
    except Fail as exc:
        msg = str(exc)
    check('6.4 no plan and no months -> Spanish Fail', 'plan' in msg.lower() and 'Elige' in msg, msg)
    check('6.4 nothing saved', conn.execute("SELECT COUNT(*) FROM payments WHERE bar_id='np'").fetchone()[0] == 0)

    # 6.5 install id cleaning
    check('6.5 clean_install_id strips quotes, dot, spaces',
          service.clean_install_id(' "5ea441d2-2364-4d52-a76e-0e3803e44f64." ') == '5ea441d2-2364-4d52-a76e-0e3803e44f64')
    check('6.5 other wrappers', service.clean_install_id("'5EA441D2-2364-4D52-A76E-0E3803E44F64';")
          == '5ea441d2-2364-4d52-a76e-0e3803e44f64'
          and service.clean_install_id('"5ea441d2-2364-4d52-a76e-0e3803e44f64".\n') == '5ea441d2-2364-4d52-a76e-0e3803e44f64')
    check('6.5 garbage still refused', raises(service.clean_install_id, '"abc."'))
guard('6', t6)


def t6_f7():
    conn = store.open_db(os.path.join(tempfile.mkdtemp(prefix='f7-', dir=tmp), 'licenses.db'))
    # F7 explicit months never take the plan price; quantity bounded
    pl = service.add_plan(conn, 'MesF7', 1, 150000)
    service.add_bar(conn, 'f7', 'F7', UID1, plan_id=pl['id'])
    pay = service.register_payment(conn, 'f7', plan_id=pl['id'], months=3, method='cash')
    check('F7 explicit months + plan: amount not derived', pay['months'] == 3 and pay['amount_cents'] is None, pay)
    pay = service.register_payment(conn, 'f7', months=2, method='cash', amount_cents=5000)
    check('F7 explicit months keeps given amount', pay['amount_cents'] == 5000)
    check('F7 explicit months with quantity 5 refused', raises(service.register_payment, conn, 'f7', months=2, quantity=5, method='cash'))
    check('F7 quantity 0 / 37 refused', raises(service.register_payment, conn, 'f7', quantity=0, method='cash')
          and raises(service.register_payment, conn, 'f7', quantity=37, method='cash'))
    n7 = conn.execute("SELECT COUNT(*) FROM payments WHERE bar_id='f7'").fetchone()[0]
    check('F7 refused ones saved nothing', n7 == 2, n7)
    pay = service.register_payment(conn, 'f7', quantity=2, method='cash')
    check('F7 plan x quantity still derives amount', pay['months'] == 2 and pay['amount_cents'] == 300000, pay)

guard('F7', t6_f7)


print('ALL PASS' if not failures else f'{failures} FAILED')
sys.exit(1 if failures else 0)
