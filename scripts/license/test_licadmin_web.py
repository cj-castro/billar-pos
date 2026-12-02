#!/usr/bin/env python3
"""Pruebas de la página web de licencias: venv/bin/python scripts/license/test_licadmin_web.py"""
import base64
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, HERE)
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

with open(os.path.join(ROOT, 'backend', 'tests', 'fixtures', 'license_test_vectors.json')) as f:
    V = json.load(f)
TEST_PUB = V['test_public_key_b64']
TEST_PRIV = V['test_private_key_b64']
UID1 = '11111111-1111-1111-1111-111111111111'
UID2 = '22222222-2222-2222-2222-222222222222'
UID3 = '33333333-3333-3333-3333-333333333333'
BASE = 'http://127.0.0.1:8765'
TOKEN = 'test-token-abc'

failures = 0


def check(name, cond, detail=''):
    global failures
    print(('PASS' if cond else 'FAIL') + ' ' + name + ('' if cond else f' {detail}'))
    if not cond:
        failures += 1


tmp = tempfile.mkdtemp(prefix='licweb-test-')
keydir = os.path.join(tmp, 'keys')
os.makedirs(keydir, mode=0o700)
KEY = os.path.join(keydir, 'private.pem')
pem = Ed25519PrivateKey.from_private_bytes(base64.b64decode(TEST_PRIV)).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
fd = os.open(KEY, os.O_WRONLY | os.O_CREAT, 0o600)
with os.fdopen(fd, 'wb') as fh:
    fh.write(pem)
PUBFILE = os.path.join(tmp, 'license_key.py')
with open(PUBFILE, 'w') as fh:
    fh.write(f'PUBLIC_KEYS: list[str] = {[TEST_PUB]!r}\n')
os.environ.update({'BILLAR_LICENSE_KEY': KEY, 'BILLAR_LICENSE_TODAY': '2027-01-10',
                   'BILLAR_LICENSE_PUBLIC_KEYS_FILE': PUBFILE})
os.environ.pop('BILLAR_LICENSE_TEST_FAIL_SIGN', None)
os.environ['BILLAR_LICENSE_DOCKER'] = '/usr/bin/true'  # nunca el docker real

from licadmin import service, store  # noqa: E402
from licadmin.web import create_app  # noqa: E402

folder = tempfile.mkdtemp(prefix='db-', dir=tmp)
DB = os.path.join(folder, 'licenses.db')
os.environ['BILLAR_LICENSE_DB'] = DB
conn = store.open_db(DB)
service.add_bar(conn, 'aaa', 'Bar Alfa', UID1, contact_name='Ana', phone='5551234567')
service.register_payment(conn, 'aaa', months=1, method='transfer', amount_cents=150000)
service.add_bar(conn, 'bbb', 'Bar Beta', UID2)
service.add_bar(conn, 'lock', 'Bar Bloqueado', UID2)
service.add_bar(conn, 'warn', 'Bar Pronto', UID2)
service.add_bar(conn, 'perp', 'Bar Perpetuo', UID2, perpetual=True)
conn.execute("UPDATE bars SET paid_until='2026-10-01' WHERE id='lock'")
conn.execute("UPDATE bars SET paid_until='2027-01-15' WHERE id='warn'")
conn.commit()
service.issue_code(conn, 'lock')
service.issue_code(conn, 'warn')
service.issue_code(conn, 'perp')
service.add_bar(conn, 'ccc', 'Bar Archivado', UID3)
service.set_archived(conn, 'ccc', True)
conn.close()

app = create_app(db_path=DB, token=TOKEN, port=8765)
c = app.test_client()
BODIES = []


def get(path, **kw):
    r = c.get(path, base_url=BASE, **kw)
    BODIES.append(r.get_data(as_text=True))
    return r


def post(path, data, csrf=True, **kw):
    d = dict(data)
    if csrf is True:
        d['csrf'] = TOKEN
    elif csrf:
        d['csrf'] = csrf
    r = c.post(path, data=d, base_url=BASE, **kw)
    BODIES.append(r.get_data(as_text=True))
    return r


def text(r):
    return r.get_data(as_text=True)


def nbars():
    cx = store.open_db(DB)
    n = cx.execute('SELECT COUNT(*) FROM bars').fetchone()[0]
    cx.close()
    return n


# 3.1
r = get('/')
t = text(r)
check('3.1 status 200', r.status_code == 200)
check('3.1 lists bars', 'Bar Alfa' in t and 'Bar Beta' in t)
check('3.1 archived hidden', 'Bar Archivado' not in t)
check('3.1 last payment', '10 ene · transferencia · $1,500' in t, 'expected "10 ene · transferencia · $1,500" in list page')
POS = [t.find(n) for n in ('Bar Bloqueado', 'Bar Pronto', 'Bar Alfa', 'Bar Perpetuo')]
check('3.1 order locked < warning < ok < perpetual', all(x >= 0 for x in POS) and POS == sorted(POS), POS)
check('3.1 stage label', 'sin licencia' in t)
check('3.1 pagado hasta', 'Pagado hasta' in t and '2027-02-09' in t)
check('3.1 dash when no payment', '—' in t)
for pg in ('/bar/nuevo', '/bar/aaa', '/bar/aaa/editar'):
    pt = text(get(pg))
    forms = re.findall(r'<form\b[^>]*method="post"[^>]*>(.*?)</form>', pt, re.S)
    ok = bool(forms) and all(f'<input type="hidden" name="csrf" value="{TOKEN}">' in f for f in forms)
    check(f'3.1 every post form on {pg} has csrf', ok, len(forms))
check('3.1 archivados', 'Bar Archivado' in text(get('/?archivados=1')))

# 3.2
n0 = nbars()
good = {'bar_id': 'nuevo1', 'name': 'Nuevo', 'install_id': UID1}
r = post('/bar/nuevo', good, csrf=False)
check('3.2 no csrf 403', r.status_code == 403)
r = post('/bar/nuevo', good, csrf='wrong')
check('3.2 wrong csrf 403', r.status_code == 403)
check('3.2 no bar created', nbars() == n0)
for host in ('evil.example', '127.0.0.1:9999', '127.0.0.1'):
    r = c.get('/', base_url='http://' + host)
    check(f'3.2 host {host} 403', r.status_code == 403, r.status_code)
for host in ('evil.example', '127.0.0.1:9999'):
    r = c.post('/bar/nuevo', data=dict(good, bar_id='evilhost', csrf=TOKEN), base_url='http://' + host)
    check(f'3.2 valid csrf + host {host} 403', r.status_code == 403, r.status_code)
check('3.2 no bar from bad host', nbars() == n0)
r = c.get('/', base_url='http://localhost:8765')
check('3.2 localhost ok', r.status_code == 200)
r = c.get('/', base_url=BASE, headers={'Host': 'evil.example'})
check('3.2 host header 403', r.status_code == 403)

# 3.3
r = post('/bar/nuevo', good)
check('3.3 valid redirect', r.status_code == 302 and r.headers['Location'].endswith('/bar/nuevo1'),
      (r.status_code, r.headers.get('Location')))
r = post('/bar/nuevo', {'bar_id': 'zz', 'name': 'Nombre <b>Tipeado</b>', 'install_id': 'malo'})
t = text(r)
check('3.3 bad install 200', r.status_code == 200 and 'install id no es válido' in t)
check('3.3 typed name kept (escaped)', 'Nombre &lt;b&gt;Tipeado&lt;/b&gt;' in t and '<b>Tipeado</b>' not in t)
r = post('/bar/nuevo', good)
check('3.3 duplicate', r.status_code == 200 and 'ya existe' in text(r))

r = post('/bar/nuevo', {'bar_id': 'nuevo', 'name': 'X', 'install_id': UID1})
check('3.3 id nuevo rejected', r.status_code == 200 and 'elcometa' in text(r) and nbars() == n0 + 1, r.status_code)

# 3.4
r = post('/bar/nuevo', {'bar_id': 'bola8', 'name': 'Bola 8', 'install_id': UID2, 'perpetual': '1'})
cx = store.open_db(DB)
lic = cx.execute("SELECT license_id FROM licenses WHERE bar_id='bola8'").fetchone()
cx.close()
check('3.4 license created', lic is not None)
check('3.4 redirect to code screen', lic and r.status_code == 302
      and r.headers['Location'].endswith('/licencia/' + lic[0]), r.headers.get('Location'))

# 3.5
r = get('/bar/aaa')
t = text(r)
check('3.5 page', r.status_code == 200 and 'Ana' in t and '5551234567' in t and UID1 in t)
check('3.5 payment amount', '$1,500' in t)
check('3.5 empty payments dash', '—' in text(get('/bar/bbb')))
check('3.5 missing bar 404', get('/bar/nope').status_code == 404)
r = post('/bar/aaa/editar', {'name': 'Alfa 2', 'contact_name': 'Ana', 'phone': '555', 'notes': 'n1', 'plan': 'pro'})
check('3.5 edit redirect', r.status_code == 302)
t = text(get('/bar/aaa'))
check('3.5 edit applied', 'Alfa 2' in t and 'n1' in t)
r = post('/bar/aaa/editar', {'name': 'Alfa 2', 'contact_name': '', 'phone': '', 'notes': '', 'plan': 'pro',
                             'perpetual': '1'})
cx = store.open_db(DB)
perp = cx.execute("SELECT perpetual FROM bars WHERE id='aaa'").fetchone()[0]
cx.close()
check('3.5 perpetual needs confirm', r.status_code == 200 and 'confirm' in text(r).lower() and perp == 0)
r = post('/bar/aaa/editar', {'name': 'Alfa 2', 'contact_name': '', 'phone': '', 'notes': '', 'plan': 'pro',
                             'perpetual': '1', 'confirmar': '1'})
cx = store.open_db(DB)
perp = cx.execute("SELECT perpetual FROM bars WHERE id='aaa'").fetchone()[0]
cx.close()
check('3.5 perpetual confirmed', r.status_code == 302 and perp == 1)
r = post('/bar/aaa/editar', {'name': '', 'contact_name': '', 'phone': '', 'notes': '', 'plan': 'pro',
                             'perpetual': '1'})
check('3.5 edit error shown', r.status_code == 200 and 'necesita un nombre' in text(r))

# 3.5b
cx = store.open_db(DB)
service.issue_code(cx, 'aaa')
cx.close()
t = text(get('/bar/aaa'))
check('3.5b no warning before change', 'Install ID cambiado' not in t)
r = post('/bar/aaa/install', {'install_id': UID3})
t = text(get('/bar/aaa'))
check('3.5b stored', r.status_code == 302 and UID3 in t)
check('3.5b warning', 'Install ID cambiado: reenvía el código' in t and 'Reenviar código' in t)
r = post('/bar/aaa/install', {'install_id': 'malo'})
cx = store.open_db(DB)
inst = cx.execute("SELECT install_id FROM bars WHERE id='aaa'").fetchone()[0]
cx.close()
check('3.5b bad id no change + message', inst == UID3 and 'no es válido' in text(r), r.status_code)

# 3.6
r = post('/bar/bbb/archivar', {})
check('3.6 archive redirect', r.status_code == 302)
check('3.6 hidden from list', 'Bar Beta' not in text(get('/')))
t = text(get('/bar/bbb'))
check('3.6 reactivar shown', 'Reactivar' in t and 'Registrar pago' not in t)
r = post('/bar/bbb/reactivar', {})
t = text(get('/bar/bbb'))
check('3.6 reactivated', r.status_code == 302 and 'Bar Beta' in text(get('/')) and 'Reactivar' not in t
      and 'Registrar pago' in t)

# ---------------------------------------------------------------- Task 4
import subprocess  # noqa: E402
from urllib.parse import unquote  # noqa: E402
from licadmin import service as svc  # noqa: E402


def fake_docker(name, ok):
    path = os.path.join(tmp, name)
    with open(path, 'w') as fh:
        fh.write('#!/bin/sh\n' + ('exit 0\n' if ok else 'echo "denied: login required" >&2\nexit 1\n'))
    os.chmod(path, 0o755)
    return path


D_OK, D_BAD = fake_docker('docker-ok', True), fake_docker('docker-bad', False)
os.environ['BILLAR_LICENSE_DOCKER'] = D_OK


def query(sql, *a):
    cx = store.open_db(DB)
    rows = cx.execute(sql, a).fetchall()
    cx.close()
    return rows


def lic_id_from(r):
    return r.headers['Location'].rsplit('/licencia/', 1)[-1]


def verifies(code):
    return svc.core.parse_and_verify(code, [TEST_PUB]) is not None


# 4.1
r = post('/bar/nuevo', {'bar_id': 'pago1', 'name': 'Bar Pago', 'install_id': UID2, 'phone': '555 123 4567'})
r = get('/bar/pago1/pago')
t = text(r)
m = re.search(r'name="nonce" value="([^"]+)"', t)
check('4.1 pago form + nonce', r.status_code == 200 and m and 'name="months"' in t and 'value="1"' in t)
N1 = m.group(1)
check('4.1 nonce differs per render', re.search(r'name="nonce" value="([^"]+)"', text(get('/bar/pago1/pago'))).group(1) != N1)
form = {'months': '1', 'method': 'transfer', 'amount': '1,500', 'note': 'abono', 'nonce': N1}
r = post('/bar/pago1/pago', form)
lid = lic_id_from(r) if r.status_code == 302 else ''
check('4.1 redirect to license', r.status_code == 302 and '/licencia/' in r.headers['Location'], r.status_code)
t = text(get('/licencia/' + lid))
code = (re.search(r'(BPL1\.[A-Za-z0-9_.-]+)', t) or [None, ''])[1]
check('4.1 code verifies', bool(code) and verifies(code))
check('4.1 pagado hasta', 'Pagado hasta' in t and '2027-02-09' in t)
check('4.1 publicada', 'Publicada' in t and 'No publicada' not in t)
wa = re.search(r'href="(https://wa\.me/52[^"]+)"', t)
check('4.1 whatsapp link', bool(wa) and wa.group(1).startswith('https://wa.me/525551234567?text=') and 'BPL1.' in unquote(wa.group(1)))
check('4.1 copy button + script', 'Copiar' in t and '<script src="/static/' in t and '<script>' not in t)
check('4.1 payment stored', query("SELECT amount_cents FROM payments WHERE bar_id='pago1'")[0][0] == 150000)
csp = c.get('/licencia/' + lid, base_url=BASE).headers['Content-Security-Policy']
check('4.1 csp script-src self only', "script-src 'self'" in csp and 'unsafe' not in csp and 'http' not in csp, csp)
check('4.1 script served', get('/static/copy.js').status_code == 200)
check('4.1 unknown license 404', get('/licencia/nope').status_code == 404)
check('4.1 publish form has csrf', f'name="csrf" value="{TOKEN}"' in text(get('/bar/pago1')))

# 4.2
r2 = post('/bar/pago1/pago', form)
check('4.2 repeat redirects to same license', r2.status_code == 302 and lic_id_from(r2) == lid, r2.headers.get('Location'))
check('4.2 one payment row', query("SELECT COUNT(*) FROM payments WHERE bar_id='pago1'")[0][0] == 1)
check('4.2 one license row', query("SELECT COUNT(*) FROM licenses WHERE bar_id='pago1'")[0][0] == 1)

# 4.3
r = post('/bar/pago1/pago', {'months': '2', 'method': 'cash', 'amount': 'abc', 'note': 'nota <i>x</i>', 'nonce': 'n3'})
t = text(r)
check('4.3 200 + spanish message', r.status_code == 200 and 'monto no es válido' in t, r.status_code)
check('4.3 typed values kept', 'abc' in t and 'nota &lt;i&gt;x&lt;/i&gt;' in t and 'value="2"' in t)
check('4.3 no payment', query("SELECT COUNT(*) FROM payments WHERE bar_id='pago1'")[0][0] == 1)
r = post('/bar/pago1/pago', {'months': '0', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'n3b'})
check('4.3 months 0 rejected', r.status_code == 200 and 'meses' in text(r))
r = post('/bar/pago1/pago', {'months': 'x', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'n3c'})
check('4.3 months text rejected', r.status_code == 200 and 'meses' in text(r))
check('4.3 still one payment', query("SELECT COUNT(*) FROM payments WHERE bar_id='pago1'")[0][0] == 1)

# 4.4
post('/bar/nuevo', {'bar_id': 'dock', 'name': 'Bar Dock', 'install_id': UID2, 'phone': '5551230000'})
os.environ['BILLAR_LICENSE_DOCKER'] = D_BAD
r = post('/bar/dock/pago', {'months': '1', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'dock1'})
dl = lic_id_from(r)
t = text(get('/licencia/' + dl))
check('4.4 code shown though unpublished', bool(re.search(r'BPL1\.', t)) and 'No publicada' in t)
check('4.4 publish error shown', 'denied' in t)
check('4.4 publicar form', f'/licencia/{dl}/publicar' in t and 'Publicar' in t)
os.environ['BILLAR_LICENSE_DOCKER'] = D_OK
r = post('/licencia/' + dl + '/publicar', {})
t = text(get('/licencia/' + dl))
check('4.4 publicar redirect', r.status_code == 302)
check('4.4 now publicada', 'Publicada' in t and 'No publicada' not in t)
check('4.4 publicar needs csrf', post('/licencia/' + dl + '/publicar', {}, csrf=False).status_code == 403)

# 4.5
post('/bar/nuevo', {'bar_id': 'keys', 'name': 'Bar Llaves', 'install_id': UID2})
OTHER = os.path.join(tmp, 'other_keys.py')
with open(OTHER, 'w') as fh:
    fh.write(f'PUBLIC_KEYS: list[str] = {[svc.pub_b64(Ed25519PrivateKey.generate())]!r}\n')
os.environ['BILLAR_LICENSE_PUBLIC_KEYS_FILE'] = OTHER
r = post('/bar/keys/pago', {'months': '1', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'k1'})
t = text(r)
check('4.5 bar page with error', r.status_code == 200 and 'Bar Llaves' in t and 'no coincide' in t, r.status_code)
check('4.5 no code text', 'BPL1.' not in t)
check('4.5 payment saved', query("SELECT COUNT(*) FROM payments WHERE bar_id='keys'")[0][0] == 1)
check('4.5 no license', query("SELECT COUNT(*) FROM licenses WHERE bar_id='keys'")[0][0] == 0)
check('4.5 marker on bar page', 'pago sin código' in text(get('/bar/keys')))
check('4.5 marker on list', 'pago sin código' in text(get('/')))
os.environ['BILLAR_LICENSE_PUBLIC_KEYS_FILE'] = PUBFILE
r = post('/bar/keys/codigo', {})
kl = lic_id_from(r) if r.status_code == 302 else ''
check('4.5 codigo redirects to screen', r.status_code == 302 and '/licencia/' in r.headers['Location'])
check('4.5 code screen', 'BPL1.' in text(get('/licencia/' + kl)))
check('4.5 marker gone', 'pago sin código' not in text(get('/bar/keys')))
check('4.5 emitir needs csrf', post('/bar/keys/codigo', {}, csrf=False).status_code == 403)
npay = query("SELECT COUNT(*) FROM payments WHERE bar_id='keys'")[0][0]
r1 = post('/bar/keys/codigo', {})
r2 = post('/bar/keys/codigo', {})
l1, l2 = lic_id_from(r1), lic_id_from(r2)
check('4.5 resend signs fresh code each time', r1.status_code == 302 and r2.status_code == 302 and l1 != l2
      and kl not in (l1, l2) and query("SELECT COUNT(*) FROM licenses WHERE bar_id='keys'")[0][0] == 3)
rows = {x['license_id']: x for x in (lambda cx: cx.execute("SELECT * FROM licenses WHERE bar_id='keys'").fetchall())(store.open_db(DB))}
check('4.5 resend codes verify, later issued_at, same paid_until',
      all(verifies(rows[i]['code']) for i in (l1, l2)) and rows[l2]['issued_at'] >= rows[l1]['issued_at']
      and rows[l1]['paid_until'] == rows[kl]['paid_until'])
check('4.5 resend adds no payment', query("SELECT COUNT(*) FROM payments WHERE bar_id='keys'")[0][0] == npay)
check('4.5 resend screen shows code', 'BPL1.' in text(get('/licencia/' + l2)))
nl = query('SELECT COUNT(*) FROM licenses')[0][0]
r = post('/bar/ccc/codigo', {})
check('4.5 archived resend message, no license', r.status_code == 200 and 'archivado' in text(r)
      and query('SELECT COUNT(*) FROM licenses')[0][0] == nl)
r = post('/bar/pago1/codigo', {})
check('4.5 codigo without error for bar with no pending', r.status_code == 302)
r = post('/bar/bbb/codigo', {})
check('4.5 codigo without payment -> message', r.status_code == 200 and 'pago' in text(r).lower())

# 4.6
r = post('/bar/bbb/pago', {'months': '1', 'method': 'oxxo', 'amount': '', 'note': '', 'nonce': 'b1'})
t = text(get('/licencia/' + lic_id_from(r)))
check('4.6 no phone no whatsapp', 'BPL1.' in t and 'wa.me' not in t)

# 4.8
before = query('SELECT COUNT(*) FROM payments')[0][0]
r = post('/bar/ccc/pago', {'months': '1', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'arch1'})
check('4.8 archived message', r.status_code == 200 and 'archivado' in text(r))
check('4.8 no payment', query('SELECT COUNT(*) FROM payments')[0][0] == before)
check('4.8 archived hides pay link', 'Registrar pago' not in text(get('/bar/ccc')))
check('4.8 pago GET missing bar 404', get('/bar/nope/pago').status_code == 404)

# 4.7 backup
r = post('/respaldar', {})
check('4.7 no git redirect', r.status_code == 302)
t = text(get('/'))
check('4.7 no git message', 'Esta carpeta no es un repositorio git' in t)
check('4.7 message shown once', 'Esta carpeta no es un repositorio git' not in text(get('/')))
check('4.7 no banner without git', 'Cambios sin respaldar' not in t)
check('4.7 no-git warning on every page', all('Sin respaldo: la carpeta de licencias no es un repositorio git' in text(get(pg))
      for pg in ('/', '/bar/aaa', '/bar/nuevo')))

gdir = os.path.join(tmp, 'gitwork')
bare = os.path.join(tmp, 'remote.git')
os.makedirs(gdir)


def git(*a, cwd=gdir):
    return subprocess.run(['git', '-C', cwd, *a], capture_output=True, text=True, check=True)


subprocess.run(['git', 'init', '--bare', '-b', 'main', bare], capture_output=True, check=True)
git('init', '-b', 'main')
git('config', 'user.email', 't@example.com')
git('config', 'user.name', 'T')
git('remote', 'add', 'origin', bare)
with open(os.path.join(gdir, 'README'), 'w') as fh:
    fh.write('x\n')
git('add', 'README')
git('commit', '-m', 'init')
git('push', '-u', 'origin', 'main')
GDB = os.path.join(gdir, 'licenses.db')
gc = store.open_db(GDB)
service.add_bar(gc, 'g1', 'Bar Git', UID1)
gc.close()
gapp = create_app(db_path=GDB, token=TOKEN, port=8765)
gcl = gapp.test_client()
t = gcl.get('/', base_url=BASE).get_data(as_text=True)
check('4.7 banner when dirty', 'Cambios sin respaldar' in t and 'Respaldar' in t)
check('4.7 banner form has csrf', f'name="csrf" value="{TOKEN}"' in t)
r = gcl.post('/respaldar', data={'csrf': TOKEN}, base_url=BASE)
check('4.7 backup redirect', r.status_code == 302)
t = gcl.get('/', base_url=BASE).get_data(as_text=True)
check('4.7 result line', 'Respaldo hecho' in t)
check('4.7 banner gone', 'Cambios sin respaldar' not in t)
check('4.7 pushed', service.backup_status(gdir) == 'clean')
t = gcl.get('/', base_url=BASE).get_data(as_text=True)
check('4.7 result line shown once', 'Respaldo hecho' not in t)
check('4.7 respaldar needs csrf', gcl.post('/respaldar', data={}, base_url=BASE).status_code == 403)

# git broken -> never hidden
_real_bs = service.backup_status
def _boom(folder_):
    raise FileNotFoundError('git')
service.backup_status = _boom
t = gcl.get('/', base_url=BASE).get_data(as_text=True)
service.backup_status = _real_bs
check('4.7 git failure warning', 'Sin respaldo: no se pudo revisar git' in t and 'no es un repositorio' not in t)
t = gcl.get('/', base_url=BASE).get_data(as_text=True)
check('4.7 clean repo no warning', 'Sin respaldo' not in t)

# export error in layout
os.remove(os.path.join(gdir, 'registry-export.json'))
os.makedirs(os.path.join(gdir, 'registry-export.json'))
gcl.post('/bar/g1/archivar', data={'csrf': TOKEN}, base_url=BASE)
t = gcl.get('/', base_url=BASE).get_data(as_text=True)
check('4.9 export error shown in layout', 'No se pudo escribir registry-export.json' in t)
os.rmdir(os.path.join(gdir, 'registry-export.json'))
gcl.post('/bar/g1/reactivar', data={'csrf': TOKEN}, base_url=BASE)
t = gcl.get('/', base_url=BASE).get_data(as_text=True)
check('4.9 export error cleared', 'No se pudo escribir registry-export.json' not in t)


# ---- fix round 1
LOGF = os.path.join(tmp, 'docker.log')
D_LOG = os.path.join(tmp, 'docker-log')
with open(D_LOG, 'w') as fh:
    fh.write(f'#!/bin/sh\necho call >> "{LOGF}"\nexit 0\n')
os.chmod(D_LOG, 0o755)
os.environ['BILLAR_LICENSE_DOCKER'] = D_OK
post('/bar/nuevo', {'bar_id': 'old1', 'name': 'Bar Viejo', 'install_id': UID2, 'phone': '5559998888'})
ra = post('/bar/old1/pago', {'months': '1', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'o1'})
oldid = lic_id_from(ra)
rb = post('/bar/old1/codigo', {})
newid = lic_id_from(rb)
check('F2 two licenses', oldid != newid)
t = text(get('/licencia/' + oldid))
check('F2 old page: replaced notice + link to latest', 'Reemplazado por un código más nuevo' in t and '/licencia/' + newid in t)
check('F2 old page: no Publicar form, no whatsapp', '/publicar' not in t and 'wa.me' not in t)
t = text(get('/licencia/' + newid))
check('F2 latest keeps Publicar-or-published and whatsapp', 'wa.me' in t and 'Reemplazado' not in t)
cx = store.open_db(DB)
cx.execute("UPDATE licenses SET published_at=NULL WHERE license_id=?", (oldid,))
cx.commit()
cx.close()
os.environ['BILLAR_LICENSE_DOCKER'] = D_LOG
r = post('/licencia/' + oldid + '/publicar', {})
check('F2 old publish refused with message', r.status_code != 302 and 'Reemplazado por un código más nuevo' in text(r), r.status_code)
check('F2 docker not called', not os.path.exists(LOGF))
check('F2 old still unpublished', query('SELECT published_at FROM licenses WHERE license_id=?', oldid)[0][0] is None)
r = post('/licencia/' + newid + '/publicar', {})
check('F2 latest publish works', r.status_code == 302 and os.path.exists(LOGF))
os.environ['BILLAR_LICENSE_DOCKER'] = D_OK

n = query("SELECT COUNT(*) FROM payments WHERE bar_id='old1'")[0][0]
for months, amt, label in (('100000', '', 'months 100000'), ('0', '', 'months 0'), ('37', '', 'months 37'),
                           ('1', '99999999999999999999', 'huge amount'), ('1', '10000000.01', 'amount over cap')):
    r = post('/bar/old1/pago', {'months': months, 'method': 'cash', 'amount': amt, 'note': 'tipeado', 'nonce': 'f3' + label})
    t = text(r)
    check(f'F3 {label}: message, values kept', r.status_code == 200 and 'class="error"' in t and 'tipeado' in t, r.status_code)
check('F3 no payment added', query("SELECT COUNT(*) FROM payments WHERE bar_id='old1'")[0][0] == n)
r = post('/bar/old1/pago', {'months': '36', 'method': 'cash', 'amount': '10000000', 'note': '', 'nonce': 'f3ok'})
check('F3 edges 36 months / $10,000,000 accepted', r.status_code == 302)

# ---- fix round 2: a new perpetual bar publishes its license
LOGP = os.path.join(tmp, 'docker-perp.log')
D_REC = os.path.join(tmp, 'docker-rec')
with open(D_REC, 'w') as fh:
    fh.write(f'#!/bin/sh\necho "$@" >> "{LOGP}"\nexit 0\n')
os.chmod(D_REC, 0o755)
UID4 = '44444444-4444-4444-4444-444444444444'
UID5 = '55555555-5555-5555-5555-555555555555'
os.environ['BILLAR_LICENSE_DOCKER'] = D_REC
r = post('/bar/nuevo', {'bar_id': 'perp2', 'name': 'Perpetuo Dos', 'install_id': UID4, 'perpetual': '1'})
pl = lic_id_from(r)
log = open(LOGP).read() if os.path.exists(LOGP) else ''
t = text(get('/licencia/' + pl))
check('G1 perpetual new bar: build+push for its install id',
      'build' in log and 'push' in log and UID4 in log, log)
check('G1 code screen says Publicada', 'Publicada' in t and 'No publicada' not in t)
os.environ['BILLAR_LICENSE_DOCKER'] = D_BAD
r = post('/bar/nuevo', {'bar_id': 'perp3', 'name': 'Perpetuo Tres', 'install_id': UID5, 'perpetual': '1'})
pl = lic_id_from(r)
t = text(get('/licencia/' + pl))
check('G1 failing docker: code shown, No publicada, Publicar', r.status_code == 302
      and bool(re.search(r'BPL1\.', t)) and 'No publicada' in t and f'/licencia/{pl}/publicar' in t)
os.environ['BILLAR_LICENSE_DOCKER'] = D_OK

# ---- final review: publish under the wrong install id
post('/bar/nuevo', {'bar_id': 'wi', 'name': 'Bar Cambio Install', 'install_id': UID2, 'phone': ''})
rw = post('/bar/wi/pago', {'months': '1', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'wi1'})
wid = lic_id_from(rw)
post('/bar/wi/install', {'install_id': UID3})
if not query("SELECT 1 FROM bars WHERE id='wi' AND install_id=?", UID3):
    for rule in app.url_map.iter_rules():
        if 'install' in rule.rule:
            post(rule.rule.replace('<bar_id>', 'wi'), {'install_id': UID3})
check('W1 install changed', bool(query("SELECT 1 FROM bars WHERE id='wi' AND install_id=?", UID3)))
cx = store.open_db(DB)
cx.execute("UPDATE licenses SET published_at=NULL WHERE license_id=?", (wid,))
cx.commit()
cx.close()
if os.path.exists(LOGF):
    os.remove(LOGF)
os.environ['BILLAR_LICENSE_DOCKER'] = D_LOG
t = text(get('/'))
check('W1 list flags the bar', re.search(r'Bar Cambio Install.*?pago sin código', t, re.S) is not None)
r = post('/licencia/' + wid + '/publicar', {}, follow_redirects=True)
check('W1 publish refused with Spanish message', 'otro install ID' in text(r), r.status_code)
check('W1 docker not called', not os.path.exists(LOGF))
os.environ['BILLAR_LICENSE_DOCKER'] = D_OK


# ---- Task 7: plans
def forms_ok(path):
    pt = text(get(path))
    forms = re.findall(r'<form\b[^>]*method="post"[^>]*>(.*?)</form>', pt, re.S)
    return bool(forms) and all(f'<input type="hidden" name="csrf" value="{TOKEN}">' in f for f in forms)


def payload_of(code):
    part = code.split('.')[1]
    return json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))


# 7.4 no plans yet
t = text(get('/bar/nuevo'))
check('7.4 bar form notice with link', 'crea un plan' in t and 'href="/planes"' in t)
t = text(get('/bar/bbb/pago'))
check('7.4 payment form notice with link', 'crea un plan' in t and 'href="/planes"' in t)
check('7.4 nav link Planes', '>Planes</a>' in text(get('/')))

# 7.1 plans screen
t = text(get('/planes'))
check('7.1 empty plans page', get('/planes').status_code == 200 and 'Nuevo plan' in t)
check('7.1 plans forms have csrf', forms_ok('/planes/nuevo'))
r = post('/planes/nuevo', {'name': 'Anual', 'months': '12', 'price': '15,000'}, csrf=False)
check('7.1 create without csrf 403', r.status_code == 403)
r = post('/planes/nuevo', {'name': 'Anual', 'months': '12', 'price': '15,000'})
check('7.1 create redirects', r.status_code == 302 and r.headers['Location'].endswith('/planes'), r.status_code)
r = post('/planes/nuevo', {'name': 'Mensual', 'months': '1', 'price': '1500'})
t = text(get('/planes'))
check('7.1 lists plans with months and price', 'Anual' in t and '12' in t and '$15,000' in t and '$1,500' in t)
check('7.1 stored cents', query("SELECT price_cents FROM plans WHERE name='Anual'")[0][0] == 1500000)
r = post('/planes/nuevo', {'name': 'Anual', 'months': '12', 'price': '1'})
check('7.1 duplicate name message', r.status_code == 200 and 'Ya existe un plan' in text(r))
r = post('/planes/nuevo', {'name': 'Malo', 'months': '40', 'price': '1'})
check('7.1 bad months message', 'meses' in text(r) and not query("SELECT 1 FROM plans WHERE name='Malo'"))
r = post('/planes/nuevo', {'name': 'Malo', 'months': '3', 'price': 'abc'})
check('7.1 bad price message', r.status_code == 200 and not query("SELECT 1 FROM plans WHERE name='Malo'"))
pid = query("SELECT id FROM plans WHERE name='Mensual'")[0][0]
check('7.1 edit form csrf', forms_ok(f'/planes/{pid}/editar'))
check('7.1 edit form prefilled', 'value="Mensual"' in text(get(f'/planes/{pid}/editar')))
r = post(f'/planes/{pid}/editar', {'name': 'Mensual', 'months': '1', 'price': '1,600.50'})
check('7.1 edit saved', r.status_code == 302 and query('SELECT price_cents FROM plans WHERE id=?', pid)[0][0] == 160050)
check('7.1 price shown with cents', '$1,600.50' in text(get('/planes')))
check('7.1 edit unknown 404', get('/planes/9999/editar').status_code == 404)
r = post(f'/planes/{pid}/desactivar', {}, csrf=False)
check('7.1 deactivate without csrf 403', r.status_code == 403)
r = post(f'/planes/{pid}/desactivar', {})
check('7.1 deactivate', r.status_code == 302 and query('SELECT active FROM plans WHERE id=?', pid)[0][0] == 0)
check('7.1 inactive hidden', 'Mensual' not in text(get('/planes')))
check('7.1 inactive shown with ?inactivos=1', 'Mensual' in text(get('/planes?inactivos=1')))
check('7.1 activate form csrf', forms_ok('/planes?inactivos=1'))
r = post(f'/planes/{pid}/activar', {})
check('7.1 activate', r.status_code == 302 and query('SELECT active FROM plans WHERE id=?', pid)[0][0] == 1)
check('7.1 deactivate unknown 404', post('/planes/9999/desactivar', {}).status_code == 404)

# 7.6 XSS
r = post('/planes/nuevo', {'name': '<script>alert(1)</script>', 'months': '2', 'price': '10'})
xt = text(get('/planes'))
check('7.6 plan name escaped', '<script>alert(1)</script>' not in xt and '&lt;script&gt;alert(1)&lt;/script&gt;' in xt)
xid = query("SELECT id FROM plans WHERE name LIKE '<script>%'")[0][0]
check('7.6 escaped in bar form select', '<script>alert(1)</script>' not in text(get('/bar/nuevo')))
post(f'/planes/{xid}/desactivar', {})

# 7.2 bar with plan
anual = query("SELECT id FROM plans WHERE name='Anual'")[0][0]
t = text(get('/bar/nuevo'))
check('7.2 select lists active plans', 'name="plan_id"' in t and 'Anual' in t and 'Mensual' in t
      and '— sin plan —' in t and 'crea un plan' not in t)
check('7.2 inactive plan not offered', '&lt;script&gt;' not in t)
r = post('/bar/nuevo', {'bar_id': 'pl1', 'name': 'Bar Plan', 'install_id': UID1 + '.', 'plan_id': str(anual)})
check('7.5 install id with trailing dot accepted', r.status_code == 302 and
      query("SELECT install_id FROM bars WHERE id='pl1'")[0][0] == UID1, r.status_code)
check('7.2 bar saved with plan', query("SELECT plan_id FROM bars WHERE id='pl1'")[0][0] == anual)
check('7.2 bar page shows plan', 'Anual' in text(get('/bar/pl1')))
check('7.2 list shows plan', re.search(r'Bar Plan.*?Anual', text(get('/')), re.S) is not None)
t = text(get('/bar/pl1/editar'))
check('7.2 edit form preselects plan', re.search(r'<option value="%d"\s+selected' % anual, t) is not None)
mensual = pid
r = post('/bar/pl1/editar', {'name': 'Bar Plan', 'plan_id': str(mensual)})
check('7.2 edit changes plan', r.status_code == 302 and query("SELECT plan_id FROM bars WHERE id='pl1'")[0][0] == mensual)
r = post('/bar/pl1/editar', {'name': 'Bar Plan', 'plan_id': ''})
check('7.2 edit to no plan', r.status_code == 302 and query("SELECT plan_id FROM bars WHERE id='pl1'")[0][0] is None)
r = post('/bar/pl1/editar', {'name': 'Bar Plan', 'plan_id': 'zzz'})
check('7.2 bad plan id message', r.status_code == 200 and 'plan' in text(r).lower()
      and query("SELECT plan_id FROM bars WHERE id='pl1'")[0][0] is None)
r = post('/bar/pl1/editar', {'name': 'Bar Plan', 'plan_id': str(xid)})
check('7.2 inactive plan refused', r.status_code == 200 and 'desactivado' in text(r))
post('/bar/pl1/editar', {'name': 'Bar Plan', 'plan_id': str(anual)})
post(f'/planes/{anual}/desactivar', {})
t = text(get('/bar/pl1/editar'))
check('7.2 own inactive plan still offered', re.search(r'<option value="%d"\s+selected' % anual, t) is not None)
post(f'/planes/{anual}/activar', {})

# 7.3 payment with plan
t = text(get('/bar/pl1/pago'))
check('7.3 payment form fields', 'name="plan_id"' in t and 'name="cantidad"' in t and '12 meses' in t
      and re.search(r'<option value="%d"[^>]*selected' % anual, t) is not None and 'crea un plan' not in t)
check('7.3 payment form csrf', forms_ok('/bar/pl1/pago'))
N = re.search(r'name="nonce" value="([^"]+)"', t).group(1)
form = {'plan_id': str(anual), 'cantidad': '1', 'method': 'cash', 'amount': '', 'note': '', 'nonce': N}
r = post('/bar/pl1/pago', form)
check('7.3 plan payment redirects to code', r.status_code == 302 and '/licencia/' in r.headers['Location'], r.status_code)
row = query("SELECT months, amount_cents, plan_name, paid_until_after FROM payments WHERE bar_id='pl1'")
check('7.3 12 months, $15,000, plan Anual', len(row) == 1 and row[0][0] == 12 and row[0][1] == 1500000
      and row[0][2] == 'Anual' and row[0][3] == '2028-01-09', [tuple(x) for x in row])
check('7.3 paid_until +12 months', query("SELECT paid_until FROM bars WHERE id='pl1'")[0][0] == '2028-01-09')
lt = text(get(r.headers['Location']))
pcode = (re.search(r'(BPL1\.[A-Za-z0-9_.-]+)', lt) or [None, ''])[1]
check('7.3 code payload plan Anual', bool(pcode) and payload_of(pcode)['plan'] == 'Anual')
r2 = post('/bar/pl1/pago', form)
check('7.3 double post -> one payment', r2.status_code == 302
      and query("SELECT COUNT(*) FROM payments WHERE bar_id='pl1'")[0][0] == 1)
r = post('/bar/pl1/pago', {'plan_id': str(anual), 'cantidad': '4', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'q4'})
check('7.3 cantidad 4 of Anual refused in Spanish', r.status_code == 200 and '1 a 36' in text(r)
      and query("SELECT COUNT(*) FROM payments WHERE bar_id='pl1'")[0][0] == 1)
r = post('/bar/pl1/pago', {'plan_id': str(anual), 'cantidad': 'x', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'q5'})
check('7.3 bad cantidad message', r.status_code == 200 and 'cantidad' in text(r).lower()
      and query("SELECT COUNT(*) FROM payments WHERE bar_id='pl1'")[0][0] == 1)
r = post('/bar/pl1/pago', {'plan_id': str(mensual), 'cantidad': '3', 'method': 'cash', 'amount': '4,000', 'note': '', 'nonce': 'q6'})
row = query("SELECT months, amount_cents, plan_name FROM payments WHERE nonce='q6'")
check('7.3 cantidad 3 mensual, explicit amount', r.status_code == 302 and row and row[0][0] == 3
      and row[0][1] == 400000 and row[0][2] == 'Mensual')
r = post('/bar/pl1/pago', {'plan_id': str(mensual), 'cantidad': '2', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'q7'})
row = query("SELECT months, amount_cents FROM payments WHERE nonce='q7'")
check('7.3 empty amount = price x cantidad', row and row[0][0] == 2 and row[0][1] == 320100)
r = post('/bar/pl1/pago', {'plan_id': '', 'months': '2', 'cantidad': '1', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'q8'})
row = query("SELECT months, plan_name FROM payments WHERE nonce='q8'")
check('7.3 no plan + months still works', r.status_code == 302 and row and row[0][0] == 2 and row[0][1] is None)
r = post('/bar/bbb/pago', {'plan_id': '', 'months': '', 'cantidad': '1', 'method': 'cash', 'amount': '', 'note': '', 'nonce': 'q9'})
check('7.3 no plan and no months -> Spanish message', r.status_code == 200 and 'plan' in text(r).lower()
      and not query("SELECT 1 FROM payments WHERE nonce='q9'"))
npay = query("SELECT COUNT(*) FROM payments WHERE bar_id='pl1'")[0][0]
r = post('/bar/pl1/pago', {'plan_id': '', 'months': '', 'cantidad': '1', 'method': 'cash', 'amount': '', 'note': 'keepme', 'nonce': 'q10'})
check('7.3 bar WITH plan, sin plan + empty months -> message, nothing recorded', r.status_code == 200
      and 'Elige un plan o escribe los meses.' in text(r) and 'keepme' in text(r)
      and query("SELECT COUNT(*) FROM payments WHERE bar_id='pl1'")[0][0] == npay)
check('7.3 payments table shows plan', 'Anual' in text(get('/bar/pl1')))
check('7.3 script served', get('/static/payment.js').status_code == 200)
t = text(get('/bar/pl1/pago'))
check('7.3 payment script, no inline script', '/static/payment.js' in t and '<script>' not in t)


# 3.7
for path in ('/', '/?archivados=1', '/bar/nuevo', '/bar/aaa', '/bar/aaa/editar', '/static/style.css', '/bar/pago1/pago', '/licencia/' + lid):
    get(path)
bad = [b for b in BODIES if 'PRIVATE KEY' in b or TEST_PRIV in b or base64.b64decode(TEST_PRIV).hex() in b]
check('3.7 no private key in pages', not bad)

# extras
r = c.get('/', base_url=BASE)
check('3.x security headers', r.headers.get('X-Frame-Options') == 'DENY' and
      r.headers.get('Cache-Control') == 'no-store')

# F5 token warning (the env flag only says "missing"; the token is never read)
WARN = 'Sin token de GitHub: no se puede publicar ni respaldar. Ver docs/DEPLOY-LICENSING.md.'
os.environ.pop('BILLAR_LICENSE_TOKEN_MISSING', None)
check('F5 no flag -> no warning', WARN not in text(get('/')))
os.environ['BILLAR_LICENSE_TOKEN_MISSING'] = '1'
try:
    c_missing = create_app(db_path=DB, token=TOKEN, port=8765).test_client()
    pages = [c_missing.get(p_, base_url=BASE).get_data(as_text=True) for p_ in ('/', '/planes', '/bar/aaa')]
    check('F5 missing token -> warning on every page', all(WARN in b for b in pages))
    os.environ['BILLAR_LICENSE_TEST'] = '1'
    c_test = create_app(db_path=DB, token=TOKEN, port=8765).test_client()
    check('F5 test mode -> no warning', WARN not in c_test.get('/', base_url=BASE).get_data(as_text=True))
finally:
    os.environ.pop('BILLAR_LICENSE_TOKEN_MISSING', None)
    os.environ.pop('BILLAR_LICENSE_TEST', None)

# U: header menu, test-mode tag, Spanish dates and labels (UI redesign)
from licadmin.web import fmt_date, fmt_datetime, fmt_due, fmt_method  # noqa: E402

pages = {p_: text(get(p_)) for p_ in ('/', '/planes', '/bar/aaa', '/bar/aaa/pago', '/planes/nuevo')}
check('U1 menu on every page', all('>Bares</a>' in b and '>Planes</a>' in b for b in pages.values()))
check('U2 Bares marked current on the list', 'class="active" aria-current="page">Bares</a>' in pages['/'])
check('U2 Planes marked current on Planes', 'class="active" aria-current="page">Planes</a>' in pages['/planes'])
check('U2 Planes active on the plan form', 'class="active">Planes</a>' in pages['/planes/nuevo'])
check('U2 Bares active on a bar page', 'class="active">Bares</a>' in pages['/bar/aaa'])
check('U3 no PRUEBA tag outside test mode', 'chip test' not in pages['/'])
os.environ['BILLAR_LICENSE_TEST'] = '1'
try:
    tb = create_app(db_path=DB, token=TOKEN, port=8765).test_client().get('/', base_url=BASE).get_data(as_text=True)
    check('U3 PRUEBA tag in test mode', 'class="chip test"' in tb and 'PRUEBA' in tb)
finally:
    os.environ.pop('BILLAR_LICENSE_TEST', None)
check('U4 long date', fmt_date('2027-02-09') == '9 feb 2027', fmt_date('2027-02-09'))
check('U4 bad date kept', fmt_date('x') == 'x')
check('U4 due in 5 days', fmt_due('2027-01-15') == 'en 5 días', fmt_due('2027-01-15'))
check('U4 due today', fmt_due('2027-01-10') == 'vence hoy')
check('U4 due tomorrow', fmt_due('2027-01-11') == 'vence mañana')
check('U4 overdue', fmt_due('2027-01-02') == 'venció hace 8 días', fmt_due('2027-01-02'))
check('U4 overdue yesterday', fmt_due('2027-01-09') == 'venció ayer')
check('U4 due of bad date empty', fmt_due('') == '')
check('U4 issued date shown local', fmt_datetime('2027-01-10T12:00:00Z').startswith('10 ene 2027, '),
      fmt_datetime('2027-01-10T12:00:00Z'))
check('U4 bad datetime kept', fmt_datetime('nope') == 'nope')
check('U5 method labels', [fmt_method(m) for m in service.METHODS] == ['transferencia', 'efectivo', 'tarjeta', 'OXXO'])
check('U5 payment form shows Spanish methods, sends codes',
      '<option value="cash"' in pages['/bar/aaa/pago'] and '>Efectivo</option>' in pages['/bar/aaa/pago'])
check('U6 manual months can be hidden by payment.js', 'id="manual-months"' in pages['/bar/aaa/pago'])
with open(os.path.join(HERE, 'licadmin', 'static', 'payment.js')) as fh:
    check('U6 payment.js hides manual months when a plan is chosen', 'manual.hidden = hasPlan' in fh.read())
b_ = pages['/bar/aaa']
check('U7 archive and install change folded under Más opciones',
      '<details class="more">' in b_ and b_.index('Más opciones') < b_.index('Archivar') and
      b_.index('Más opciones') < b_.index('name="install_id"'))
check('U8 list counters', 'Necesitan atención' in pages['/'] and 'Bares activos' in pages['/'])
check('U8 due date shown with days left', 'en 5 días' in pages['/'])

print('ALL PASS' if not failures else f'{failures} FAILED')
sys.exit(1 if failures else 0)
