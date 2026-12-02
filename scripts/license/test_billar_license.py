#!/usr/bin/env python3
"""Pruebas de billar-license: python3 scripts/license/test_billar_license.py"""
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
TOOL = os.path.join(HERE, 'billar-license')
spec = importlib.util.spec_from_file_location(
    'license_core', os.path.join(ROOT, 'backend', 'app', 'services', 'license_core.py'))
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

with open(os.path.join(ROOT, 'backend', 'tests', 'fixtures', 'license_test_vectors.json')) as f:
    V = json.load(f)
TEST_PUB = V['test_public_key_b64']
UID1 = '11111111-1111-1111-1111-111111111111'
UID2 = '22222222-2222-2222-2222-222222222222'

failures = 0


def check(name, cond, detail=''):
    global failures
    print(('PASS' if cond else 'FAIL') + ' ' + name + ('' if cond else f' {detail}'))
    if not cond:
        failures += 1


def write_pubkeys(folder, keys):
    """A stand-in for backend/app/services/license_key.py with these PUBLIC_KEYS."""
    path = os.path.join(folder, 'license_key.py')
    with open(path, 'w') as fh:
        fh.write(f'PUBLIC_KEYS: list[str] = {keys!r}\n')
    return path


class Env:
    def __init__(self, with_key=True):
        self.tmp = tempfile.mkdtemp(prefix='billar-lic-test-')
        self.key = os.path.join(self.tmp, 'keys', 'private.pem')
        self.db = os.path.join(self.tmp, 'db', 'licenses.db')
        # The system's public key is the TEST key, whatever the repo file holds.
        self.pubkeys = write_pubkeys(self.tmp, [TEST_PUB])
        if with_key:
            os.makedirs(os.path.dirname(self.key), mode=0o700)
            raw = base64.b64decode(V['test_private_key_b64'])
            pem = Ed25519PrivateKey.from_private_bytes(raw).private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption())
            fd = os.open(self.key, os.O_WRONLY | os.O_CREAT, 0o600)
            with os.fdopen(fd, 'wb') as fh:
                fh.write(pem)

    def run(self, *args, today='2027-01-10', extra_env=None):
        env = dict(os.environ, HOME=self.tmp, BILLAR_LICENSE_KEY=self.key,
                   BILLAR_LICENSE_DB=self.db, BILLAR_LICENSE_TODAY=today,
                   BILLAR_LICENSE_PUBLIC_KEYS_FILE=self.pubkeys,
                   BILLAR_LICENSE_DOCKER='/usr/bin/false')  # nunca el docker real
        env.update(extra_env or {})
        return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, env=env)

    def q(self, sql, *params):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def bar(self, bar_id='b1'):
        rows = self.q('SELECT * FROM bars WHERE id=?', bar_id)
        return rows[0] if rows else None

    def payments(self, bar_id='b1'):
        return self.q('SELECT * FROM payments WHERE bar_id=? ORDER BY id', bar_id)

    def licenses(self, bar_id='b1'):
        return self.q('SELECT * FROM licenses WHERE bar_id=? ORDER BY issued_at, rowid', bar_id)

    def add(self, bar_id='b1', *flags):
        return self.run('bar', 'add', bar_id, '--name', 'Bar Uno', '--install-id', UID1, *flags)


def code_of(res):
    lines = [ln for ln in res.stdout.splitlines() if ln.startswith('BPL1.')]
    return lines[0] if lines else ''


def paid(env, months, today='2027-01-10', bar='b1'):
    return env.run('paid', bar, '--months', str(months), '--method', 'transfer',
                   '--no-publish', today=today)


# 6.1 keygen
e = Env(with_key=False)
r = e.run('keygen')
pub = r.stdout.splitlines()[0] if r.stdout else ''
check('6.1 keygen exit 0', r.returncode == 0, r.stderr)
check('6.1 keygen writes mode 600 file', os.path.exists(e.key) and stat.S_IMODE(os.stat(e.key).st_mode) == 0o600)
check('6.1 keygen dir mode 700', stat.S_IMODE(os.stat(os.path.dirname(e.key)).st_mode) == 0o700)
check('6.1 keygen prints 44-char public key', len(pub) == 44 and len(base64.b64decode(pub)) == 32, pub)
pem_text = open(e.key).read()
loaded = serialization.load_pem_private_key(pem_text.encode(), password=None)
derived_pub = base64.b64encode(loaded.public_key().public_bytes(
    serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
raw_priv = base64.b64encode(loaded.private_bytes(
    serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())).decode()
pem_body = ''.join(pem_text.strip().splitlines()[1:-1])
both = r.stdout + r.stderr
check('6.1 keygen line 1 is the public key derived from the PEM', pub == derived_pub)
check('6.1 keygen never prints private key (raw b64, PEM, PEM body)',
      raw_priv not in both and pem_text.strip() not in both and pem_body not in both and 'PRIVATE' not in both)
check('6.1 keygen prints exactly two lines', len(r.stdout.splitlines()) == 2 and r.stderr == '', r.stdout)
before = open(e.key, 'rb').read()
r = e.run('keygen')
check('refuses to overwrite a key', r.returncode != 0 and open(e.key, 'rb').read() == before)

# keygen directory handling
e = Env(with_key=False)
os.makedirs(os.path.join(e.tmp, 'existing'), mode=0o755)
os.chmod(os.path.join(e.tmp, 'existing'), 0o755)
e.key = os.path.join(e.tmp, 'existing', 'k.pem')
r = e.run('keygen')
check('keygen does not chmod an existing directory',
      r.returncode == 0 and stat.S_IMODE(os.stat(os.path.join(e.tmp, 'existing')).st_mode) == 0o755, r.stderr)
check('keygen in existing dir still writes 600 key', stat.S_IMODE(os.stat(e.key).st_mode) == 0o600)
e = Env(with_key=False)
cwd = os.path.join(e.tmp, 'cwd')
os.makedirs(cwd)
os.chmod(cwd, 0o755)
env2 = dict(os.environ, HOME=e.tmp, BILLAR_LICENSE_KEY='bare.pem')
r = subprocess.run([sys.executable, TOOL, 'keygen'], capture_output=True, text=True, env=env2, cwd=cwd)
check('keygen with bare filename writes in cwd, mode 600, does not chmod cwd',
      r.returncode == 0 and stat.S_IMODE(os.stat(os.path.join(cwd, 'bare.pem')).st_mode) == 0o600
      and stat.S_IMODE(os.stat(cwd).st_mode) == 0o755, r.stderr)
e = Env(with_key=False)
e.key = os.path.join(e.tmp, 'newdir', 'k.pem')
e.run('keygen')
check('keygen creates a new directory with mode 700', stat.S_IMODE(os.stat(os.path.dirname(e.key)).st_mode) == 0o700)

# 6.2 rule
e = Env()
e.add()
r = paid(e, 1)
check('6.2 first payment 2027-01-10 +1 month -> 2027-02-09', e.bar()['paid_until'] == '2027-02-09', r.stderr)
# 6.3 early payment extends
r = paid(e, 1, today='2027-01-20')
check('6.3 early payment extends from current paid_until -> 2027-03-09',
      e.bar()['paid_until'] == '2027-03-09', r.stderr)
# late payment starts from today
r = paid(e, 1, today='2027-06-01')
check('late payment starts from today -> 2027-06-30', e.bar()['paid_until'] == '2027-06-30')

# month clamp: 2027-01-31 + 1 month = 2027-02-28, minus 1 day = 2027-02-27
e2 = Env()
e2.add()
paid(e2, 1, today='2027-01-31')
check('Jan 31 + 1 month clamps (-> 2027-02-27)', e2.bar()['paid_until'] == '2027-02-27')
e2 = Env()
e2.add()
paid(e2, 1, today='2028-01-31')
check('Jan 31 leap year clamps (-> 2028-02-28)', e2.bar()['paid_until'] == '2028-02-28')

# 6.5 code verifies
e = Env()
e.add()
r = paid(e, 3)
code = code_of(r)
try:
    p = core.parse_and_verify(code, [TEST_PUB])
    ok = p['paid_until'] == '2027-04-09' and p['install_id'] == UID1 and p['bar_id'] == 'b1' \
        and p['grace_days'] == 14 and p['readonly_days'] == 30 and p['plan'] == 'standard' \
        and p['issued_at'].endswith('Z') and p['v'] == 1
except core.LicenseError as exc:
    ok = False
check('6.5 printed code verifies with TEST public key and has right fields', ok)
check('output shows name and paid_until', 'Bar Uno' in r.stdout and '2027-04-09' in r.stdout)

# 6.6 payments recorded
e = Env()
e.add()
e.run('paid', 'b1', '--months', '2', '--method', 'oxxo', '--note', 'folio 123', '--no-publish')
pay = e.payments()[0]
check('6.6 payment has method and note', pay['method'] == 'oxxo' and pay['note'] == 'folio 123' and pay['months'] == 2, pay)
check('6.6 licenses recorded with code', e.licenses()[0]['code'].startswith('BPL1.'))
db_bytes = open(e.db, 'rb').read()
check('database holds no private key', b'PRIVATE' not in db_bytes and V['test_private_key_b64'].encode() not in db_bytes)
r = e.run('paid', 'b1', '--months', '1', '--method', 'bitcoin', '--no-publish')
check('invalid method refused', r.returncode != 0)

# 6.4 perpetual
e = Env()
e.add('bola8', '--perpetual')
r = e.run('issue', 'bola8', '--no-publish')
try:
    p = core.parse_and_verify(code_of(r), [TEST_PUB])
    ok = p['paid_until'] is None
except core.LicenseError:
    ok = False
check('6.4 perpetual bar issues paid_until null', ok, r.stderr)
check('6.4 perpetual output says sin vencimiento', 'sin vencimiento' in r.stdout)
r = e.run('paid', 'bola8', '--months', '1', '--method', 'cash', '--no-publish')
check('refuses paid on perpetual bar', r.returncode != 0 and not e.payments('bola8'))

# issue without payments
e = Env()
e.add()
r = e.run('issue', 'b1', '--no-publish')
check('issue with no payments refused', r.returncode != 0)

# set-install + re-issue
paid(e, 1)
r = e.run('bar', 'set-install', 'b1', UID2)
r = e.run('issue', 'b1', '--no-publish')
check('re-issue uses the new install id', core.parse_and_verify(code_of(r), [TEST_PUB])['install_id'] == UID2, r.stderr)

# list
r = e.run('list', today='2027-01-12')
check('list shows id, name, paid until, stage, last payment',
      all(s in r.stdout for s in ('b1', 'Bar Uno', '2027-02-09', 'etapa: ', 'transfer')), r.stdout)
r = e.run('list', today='2027-02-15')
check('list stage is grace after paid_until', 'etapa: gracia' in r.stdout, r.stdout)

# 6.7 insecure key
for mode in (0o640, 0o604):
    e = Env()
    e.add()
    os.chmod(e.key, mode)
    r = e.run('paid', 'b1', '--months', '1', '--method', 'cash', '--no-publish')
    check(f'6.7 refuses key with mode {oct(mode)}', r.returncode != 0 and 'chmod 600' in r.stderr
          and not e.payments(), r.stderr)
    r = e.run('issue', 'b1', '--no-publish')
    check(f'6.7 issue refuses key with mode {oct(mode)}', r.returncode != 0)

# payment persists even if signing fails
e = Env()
e.add()
r = e.run('paid', 'b1', '--months', '1', '--method', 'cash', '--no-publish',
          extra_env={'BILLAR_LICENSE_TEST_FAIL_SIGN': '1'})
check('payment persisted when signing fails; exit non-zero',
      r.returncode != 0 and len(e.payments()) == 1 and e.bar()['paid_until'] == '2027-02-09'
      and 'falla simulada' in r.stderr, r.stderr)

# install id validation
e = Env()
r = e.run('bar', 'add', 'b1', '--name', 'X', '--install-id', ' ' + UID1.replace('1', 'A', 3) + ' ')
check('install id: uppercase + spaces accepted and normalised',
      r.returncode == 0 and e.bar()['install_id'] == UID1.replace('1', 'a', 3), r.stderr)
r = e.run('bar', 'add', 'b2', '--name', 'X', '--install-id', 'abc')
check('install id: abc rejected (Spanish message)', r.returncode != 0 and 'install id' in r.stderr and e.bar('b2') is None)
r = e.run('bar', 'set-install', 'b1', 'abc')
check('set-install: abc rejected', r.returncode != 0)
r = e.run('bar', 'set-install', 'b1', UID2 + '\n')
check('set-install: trailing newline trimmed', r.returncode == 0 and e.bar()['install_id'] == UID2)
conn = sqlite3.connect(e.db)
conn.execute("UPDATE bars SET install_id='bad' WHERE id='b1'")
conn.commit()
conn.close()
e.run('paid', 'b1', '--months', '1', '--method', 'cash', '--no-publish')
r = e.run('publish', 'b1')
check('publish rejects a bad stored install id', r.returncode != 0 and 'install id' in r.stderr)

# publish with a fake docker: success and failure
e = Env()
e.add()
fake = os.path.join(e.tmp, 'fakedocker')
log = os.path.join(e.tmp, 'docker.log')
with open(fake, 'w') as fh:
    fh.write(f'#!/bin/sh\necho "$@" >> {log}\n[ "$FAKE_FAIL" = 1 ] && exit 1\nexit 0\n')
os.chmod(fake, 0o755)
r = e.run('paid', 'b1', '--months', '1', '--method', 'card', extra_env={'BILLAR_LICENSE_DOCKER': fake})
calls = open(log).read().splitlines()
check('publish runs docker build then push with tag',
      r.returncode == 0 and len(calls) == 2 and calls[0].startswith('build -t ghcr.io/cj-castro/billar-pos-license:11111111-1111-1111-1111-111111111111 ')
      and calls[1] == 'push ghcr.io/cj-castro/billar-pos-license:11111111-1111-1111-1111-111111111111', (calls, r.stderr))
r = e.run('paid', 'b1', '--months', '1', '--method', 'card',
          extra_env={'BILLAR_LICENSE_DOCKER': fake, 'FAKE_FAIL': '1'})
check('docker failure: non-zero exit but code still printed', r.returncode != 0 and code_of(r) != '' and 'no se pudo publicar' in r.stderr)

# publish after an install change must refuse (the code names the old install)
e = Env()
e.add()
fake = os.path.join(e.tmp, 'fakedocker2')
log = os.path.join(e.tmp, 'docker2.log')
with open(fake, 'w') as fh:
    fh.write(f'#!/bin/sh\necho "$@" >> {log}\nexit 0\n')
os.chmod(fake, 0o755)
e.run('paid', 'b1', '--months', '1', '--method', 'cash', '--no-publish')
e.run('bar', 'set-install', 'b1', UID2)
r = e.run('publish', 'b1', extra_env={'BILLAR_LICENSE_DOCKER': fake})
check('publish after set-install: exit 1, Spanish message, docker not called',
      r.returncode == 1 and 'otro install ID' in r.stderr and not os.path.exists(log), (r.returncode, r.stderr))
e.run('issue', 'b1', '--no-publish')
r = e.run('publish', 'b1', extra_env={'BILLAR_LICENSE_DOCKER': fake})
check('publish after re-issue works', r.returncode == 0 and os.path.exists(log), (r.returncode, r.stderr))
# default docker is a harmless stub
e = Env()
e.add()
r = e.run('paid', 'b1', '--months', '1', '--method', 'cash')
check('default docker is the harmless stub (never the real one)', r.returncode != 0 and 'docker' in r.stderr.lower(), r.stderr)

# 3b the new code must verify against the system's public key (license_key.py)
other_pub = base64.b64encode(Ed25519PrivateKey.generate().public_key().public_bytes(
    serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
e = Env()
e.add()
write_pubkeys(e.tmp, [other_pub])
r = paid(e, 1)
check('3b private key does not match the system public key: refused, exit non-zero, Spanish message',
      r.returncode != 0 and 'Tu llave privada no coincide con la llave pública del sistema' in r.stderr
      and code_of(r) == '', (r.returncode, r.stderr, r.stdout))
check('3b ...the payment stays saved, no license recorded',
      len(e.payments()) == 1 and e.bar()['paid_until'] == '2027-02-09' and not e.licenses())
r = e.run('issue', 'b1', '--no-publish')
check('3b issue refuses too', r.returncode != 0 and 'no coincide' in r.stderr and code_of(r) == '', r.stderr)
write_pubkeys(e.tmp, [other_pub, TEST_PUB])
r = e.run('issue', 'b1', '--no-publish')
check('3b any one matching key in PUBLIC_KEYS is enough', r.returncode == 0 and code_of(r) != '', r.stderr)
write_pubkeys(e.tmp, [])
r = e.run('issue', 'b1', '--no-publish')
check('3b no public key in the system yet: refused, no code (service rule)',
      r.returncode != 0 and code_of(r) == '' and 'no tiene llave pública' in r.stderr,
      (r.returncode, r.stderr))
e.pubkeys = os.path.join(e.tmp, 'missing', 'license_key.py')
r = e.run('issue', 'b1', '--no-publish')
check('3b system public key file missing: refused', r.returncode != 0 and code_of(r) == '', r.stderr)
r = subprocess.run([sys.executable, '-c', (
    'import importlib.machinery, importlib.util, sys; '
    'loader = importlib.machinery.SourceFileLoader("bl", sys.argv[1]); '
    'spec = importlib.util.spec_from_loader("bl", loader); m = importlib.util.module_from_spec(spec); '
    'loader.exec_module(m); print(m.service.public_keys_path())'), TOOL],
    capture_output=True, text=True, env={k: v for k, v in os.environ.items()
                                         if k != 'BILLAR_LICENSE_PUBLIC_KEYS_FILE'})
check('3b by default the tool reads backend/app/services/license_key.py of this repo',
      r.stdout.strip() == os.path.join(ROOT, 'backend', 'app', 'services', 'license_key.py'),
      (r.stdout, r.stderr[-300:]))

# 2.1 contact and phone stored
e = Env()
r = e.add('b1', '--contact', 'Juan', '--phone', '3312345678')
check('2.1 bar add --contact --phone stored', r.returncode == 0 and e.bar()['contact_name'] == 'Juan'
      and e.bar()['phone'] == '3312345678', r.stderr)
r = e.run('bar', 'add', 'b2', '--name', 'Dos', '--install-id', UID2)
check('2.1 contact and phone optional (empty)', r.returncode == 0 and e.bar('b2')['contact_name'] == ''
      and e.bar('b2')['phone'] == '', r.stderr)
check('2.1 bar add duplicate refused', e.add().returncode != 0)
# 2.2 amount
r = e.run('paid', 'b1', '--months', '1', '--method', 'cash', '--amount', '1,500', '--no-publish')
check('2.2 paid --amount "1,500" stores 150000', r.returncode == 0 and e.payments()[0]['amount_cents'] == 150000, r.stderr)
r = e.run('paid', 'b1', '--months', '1', '--method', 'cash', '--no-publish')
check('2.2 paid without --amount stores NULL', e.payments()[1]['amount_cents'] is None, e.payments())
r = e.run('paid', 'b1', '--months', '1', '--method', 'cash', '--amount', 'abc', '--no-publish')
check('2.2 paid --amount abc exits 1, Spanish message, nothing recorded',
      r.returncode == 1 and 'monto' in r.stderr and len(e.payments()) == 2
      and len(e.licenses()) == 2, (r.returncode, r.stderr))
# 2.3 list format
r = e.run('list', today='2027-01-12')
line = r.stdout.strip().splitlines()[0]
parts = line.split(' | ')
check('2.3 list prints id | name | pagado hasta | etapa | último pago',
      len(parts) == 5 and parts[0] == 'b1' and parts[1] == 'Bar Uno' and parts[2].startswith('pagado hasta: ')
      and parts[3].startswith('etapa: ') and parts[4].startswith('último pago: '), line)
check('2.3 list is sorted by id', [ln.split(' | ')[0] for ln in r.stdout.splitlines()] == ['b1', 'b2'], r.stdout)

# fix round 1: bad bar ids
e = Env()
for bad in ('nuevo', 'a/b'):
    r = e.add(bad)
    check(f'2.x bar add {bad!r} exits 1', r.returncode == 1 and 'ERROR' in r.stderr, r.stderr)
    check(f'2.x bar add {bad!r} creates nothing', e.bar(bad) is None)

# ---------------------------------------------------------------- task 6: plans in the CLI
e = Env()
r = e.run('plan', 'add', 'Mensual', '--months', '1', '--price', '1500')
check('6.6 plan add exit 0', r.returncode == 0, r.stderr)
check('6.6 plan stored in cents', e.q('SELECT name, months, price_cents FROM plans')
      == [{'name': 'Mensual', 'months': 1, 'price_cents': 150000}], e.q('SELECT * FROM plans'))
r = e.run('plan', 'list')
check('6.6 plan list shows it', r.returncode == 0 and 'Mensual' in r.stdout and '1500' in r.stdout.replace(',', ''), r.stdout)
r = e.run('plan', 'add', 'Mensual', '--months', '1', '--price', '1')
check('6.6 duplicate plan: exit 1, Spanish ERROR', r.returncode == 1 and r.stderr.startswith('ERROR:'), r.stderr)
r = e.run('plan', 'add', 'Raro', '--months', '40', '--price', '1')
check('6.6 months 40 refused', r.returncode == 1 and e.q('SELECT COUNT(*) AS n FROM plans')[0]['n'] == 1)
r = e.run('bar', 'add', 'b1', '--name', 'Bar Uno', '--install-id', UID1, '--plan', 'Mensual')
check('6.6 bar add --plan', r.returncode == 0 and e.q('SELECT plan_id FROM bars')[0]['plan_id'] is not None, r.stderr)
r = e.run('bar', 'add', 'b2', '--name', 'Dos', '--install-id', UID2, '--plan', 'Nada')
check('6.6 bar add unknown plan refused', r.returncode == 1 and not e.q("SELECT 1 FROM bars WHERE id='b2'"), r.stderr)
r = e.run('paid', 'b1', '--method', 'cash', '--no-publish')
pays = e.q('SELECT months, amount_cents, plan_name FROM payments')
check('6.6 paid from the bar plan: +1 month, 150000', r.returncode == 0 and e.bar()['paid_until'] == '2027-02-09'
      and pays == [{'months': 1, 'amount_cents': 150000, 'plan_name': 'Mensual'}], (r.stderr, pays))
e.run('plan', 'add', 'Anual', '--months', '12', '--price', '12000')
r = e.run('paid', 'b1', '--plan', 'Anual', '--quantity', '2', '--method', 'cash', '--no-publish')
check('6.6 paid --plan --quantity 2 -> 24 months', r.returncode == 0
      and e.q('SELECT months, amount_cents FROM payments ORDER BY id DESC')[0] == {'months': 24, 'amount_cents': 2400000}, r.stderr)
r = e.run('paid', 'b1', '--plan', 'Anual', '--quantity', '4', '--method', 'cash', '--no-publish')
check('6.6 quantity too big refused', r.returncode == 1 and len(e.payments()) == 2, r.stderr)
r = e.run('paid', 'b1', '--plan', 'Anual', '--amount', '999', '--method', 'cash', '--no-publish')
check('6.6 --amount overrides price', r.returncode == 0 and e.q('SELECT amount_cents FROM payments ORDER BY id DESC')[0]['amount_cents'] == 99900, r.stderr)
r = e.run('paid', 'b1', '--plan', 'Nada', '--method', 'cash', '--no-publish')
check('6.6 paid unknown plan refused', r.returncode == 1 and 'ERROR' in r.stderr)
r = e.run('bar', 'add', 'np', '--name', 'Sin Plan', '--install-id', UID2)
r = e.run('paid', 'np', '--method', 'cash', '--no-publish')
check('6.6 paid without plan or months refused, Spanish', r.returncode == 1 and 'plan' in r.stderr.lower()
      and not e.q("SELECT 1 FROM payments WHERE bar_id='np'"), r.stderr)

# F7 --months cannot be mixed with --plan / --quantity; paid prints the amount
npay = len(e.payments())
r = e.run('paid', 'b1', '--plan', 'Mensual', '--months', '3', '--method', 'cash', '--no-publish')
check('F7 --months with --plan refused', r.returncode == 1 and '--months' in r.stderr and len(e.payments()) == npay, r.stderr)
r = e.run('paid', 'np', '--months', '2', '--quantity', '5', '--method', 'cash', '--no-publish')
check('F7 --months with --quantity refused', r.returncode == 1 and '--quantity' in r.stderr
      and not e.q("SELECT 1 FROM payments WHERE bar_id='np'"), r.stderr)
r = e.run('paid', 'np', '--months', '2', '--method', 'cash', '--no-publish')
check('F7 --months alone works, no amount', r.returncode == 0 and e.q("SELECT months, amount_cents FROM payments WHERE bar_id='np'")
      == [{'months': 2, 'amount_cents': None}], r.stderr)
r = e.run('paid', 'b1', '--plan', 'Anual', '--method', 'cash', '--no-publish')
check('F7 paid prints the amount', r.returncode == 0 and 'Monto: $12,000' in r.stdout, r.stdout)

print('FAILED' if failures else 'ALL PASS')
sys.exit(1 if failures else 0)
