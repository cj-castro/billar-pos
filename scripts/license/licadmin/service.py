"""Operaciones de licencias: bares, pagos, códigos, publicación y respaldo."""
import base64
import calendar
import importlib.util
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE = os.path.dirname(os.path.abspath(__file__))
SERVICES = os.path.normpath(os.path.join(HERE, '..', '..', '..', 'backend', 'app', 'services'))
CORE_PATH = os.path.join(SERVICES, 'license_core.py')
PUBLIC_KEYS_PATH = os.path.join(SERVICES, 'license_key.py')
IMAGE = 'ghcr.io/cj-castro/billar-pos-license'
MAX_MONTHS = 36
MAX_AMOUNT_CENTS = 1_000_000_000
MAX_AMOUNT_MSG = 'El monto es demasiado grande (máximo $10,000,000).'
METHODS = ('transfer', 'cash', 'card', 'oxxo')
STAGE_LABELS = {'ok': 'ok', 'warning': 'vence pronto', 'grace': 'gracia', 'read_only': 'solo lectura',
                'locked': 'bloqueado', 'none': 'sin licencia'}
STAGE_RANK = {'locked': 0, 'read_only': 1, 'grace': 2, 'warning': 3, 'none': 4, 'ok': 5}


def _load_core():
    spec = importlib.util.spec_from_file_location('license_core', CORE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = _load_core()


class Fail(Exception):
    pass


BAR_ID_RE = re.compile(r'[a-z0-9][a-z0-9_-]*')
UUID_RE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')


def clean_install_id(value):
    text = (value or '').lower()
    while True:  # espacios, comillas y puntuación final de un ID copiado y pegado
        cleaned = text.strip().strip('"\'`\u201c\u201d\u2018\u2019\u00ab\u00bb').rstrip('.,;:')
        if cleaned == text:
            break
        text = cleaned
    if not UUID_RE.fullmatch(text):
        raise Fail('El install id no es válido. Debe ser un UUID como '
                   '123e4567-e89b-12d3-a456-426614174000 (cópialo de Configuración > Licencia).')
    return text


def key_path():
    return os.environ.get('BILLAR_LICENSE_KEY') or os.path.expanduser('~/.billar-license/private.pem')


def public_keys_path():
    # BILLAR_LICENSE_PUBLIC_KEYS_FILE: solo para pruebas.
    return os.environ.get('BILLAR_LICENSE_PUBLIC_KEYS_FILE') or PUBLIC_KEYS_PATH


def system_public_keys():
    path = public_keys_path()
    if not os.path.exists(path):
        raise Fail(f'No se encontró el archivo de llaves públicas del sistema: {path}')
    spec = importlib.util.spec_from_file_location('license_key', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return list(getattr(mod, 'PUBLIC_KEYS', None) or [])


def today():
    override = os.environ.get('BILLAR_LICENSE_TODAY')  # solo para pruebas
    return date.fromisoformat(override) if override else date.today()


def now_iso():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def pub_b64(private_key):
    raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode('ascii')


def load_private_key():
    path = key_path()
    if not os.path.exists(path):
        raise Fail(f'No existe la llave privada en {path}. Ejecuta primero: billar-license keygen')
    if stat.S_IMODE(os.stat(path).st_mode) & 0o077:
        raise Fail(f'La llave {path} es legible por otros usuarios. Corrige con: chmod 600 "{path}"')
    with open(path, 'rb') as f:
        key = serialization.load_pem_private_key(f.read(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise Fail('La llave no es Ed25519.')
    return key


def private_b64(key):
    raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                            serialization.NoEncryption())
    return base64.b64encode(raw).decode('ascii')


def add_months(d, n):
    month_index = d.month - 1 + n
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def new_paid_until(current, months, now):
    base = now if not current else max(now, date.fromisoformat(current) + timedelta(days=1))
    return (add_months(base, months) - timedelta(days=1)).isoformat()


# ---------------------------------------------------------------- export

def _export(conn):
    """Escribe registry-export.json junto a la base. Solo se escribe, nunca se lee."""
    row = conn.execute('PRAGMA database_list').fetchone()
    db_file = row['file'] if row else ''
    if not db_file:
        return
    folder = os.path.dirname(db_file)
    data = {
        'bars': [dict(r) for r in conn.execute('SELECT * FROM bars ORDER BY id')],
        'plans': [dict(r) for r in conn.execute('SELECT * FROM plans ORDER BY id')],
        'payments': [dict(r) for r in conn.execute('SELECT * FROM payments ORDER BY id')],
        'licenses': [dict(r) for r in conn.execute('SELECT * FROM licenses ORDER BY issued_at, license_id')],
    }
    fd, tmp = tempfile.mkstemp(dir=folder, prefix='.export-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write('\n')
        os.replace(tmp, os.path.join(folder, 'registry-export.json'))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


_export_error = None


def last_export_error():
    """Último fallo al escribir registry-export.json (None si el último intento funcionó)."""
    return _export_error


def _done(conn):
    global _export_error
    conn.commit()
    try:
        _export(conn)
        _export_error = None
    except Exception as exc:  # la base ya quedó guardada; el export es solo una copia legible
        _export_error = f'{type(exc).__name__}: {exc}'


# ---------------------------------------------------------------- bars

def _row(conn, bar_id):
    row = conn.execute('SELECT * FROM bars WHERE id=?', (bar_id,)).fetchone()
    if not row:
        raise Fail(f'No existe el bar "{bar_id}".')
    return row


def _bar_dict(conn, bar_id):
    data = dict(_row(conn, bar_id))
    plan = _plan_row(conn, data.get('plan_id')) if data.get('plan_id') else None
    data['plan_name'] = plan['name'] if plan else None
    return data


# ---------------------------------------------------------------- plans

MAX_NAME = 40


def _plan_row(conn, plan_id):
    return conn.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone()


def _plan_dict(conn, row):
    in_use = bool(conn.execute('SELECT 1 FROM bars WHERE plan_id=? UNION ALL SELECT 1 FROM payments WHERE plan_id=? LIMIT 1',
                               (row['id'], row['id'])).fetchone())
    return {'id': row['id'], 'name': row['name'], 'months': row['months'], 'price_cents': row['price_cents'],
            'active': bool(row['active']), 'in_use': in_use}


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _check_plan_fields(name, months, price_cents):
    name = (name or '').strip()
    if not name or len(name) > MAX_NAME:
        raise Fail(f'El plan necesita un nombre de 1 a {MAX_NAME} letras.')
    if not _is_int(months) or not 1 <= months <= MAX_MONTHS:
        raise Fail(f'Los meses del plan deben ser un número entero de 1 a {MAX_MONTHS}.')
    if not _is_int(price_cents) or price_cents < 0:
        raise Fail('El precio debe ser un número entero de centavos, cero o más.')
    if price_cents > MAX_AMOUNT_CENTS:
        raise Fail(MAX_AMOUNT_MSG)
    return name


def _plan_taken(conn, name, except_id=None):
    row = conn.execute('SELECT id FROM plans WHERE name=?', (name,)).fetchone()
    if row and row['id'] != except_id:
        raise Fail(f'Ya existe un plan llamado "{name}".')


def add_plan(conn, name, months, price_cents):
    name = _check_plan_fields(name, months, price_cents)
    _plan_taken(conn, name)
    cur = conn.execute('INSERT INTO plans(name,months,price_cents,active,created_at) VALUES(?,?,?,1,?)',
                       (name, months, price_cents, now_iso()))
    _done(conn)
    return _plan_dict(conn, _plan_row(conn, cur.lastrowid))


def _plan_or_fail(conn, plan_id):
    row = _plan_row(conn, plan_id) if _is_int(plan_id) else None
    if not row:
        raise Fail('No existe ese plan.')
    return row


def edit_plan(conn, plan_id, *, name, months, price_cents):
    _plan_or_fail(conn, plan_id)
    name = _check_plan_fields(name, months, price_cents)
    _plan_taken(conn, name, plan_id)
    conn.execute('UPDATE plans SET name=?, months=?, price_cents=? WHERE id=?', (name, months, price_cents, plan_id))
    _done(conn)
    return _plan_dict(conn, _plan_row(conn, plan_id))


def set_plan_active(conn, plan_id, active):
    _plan_or_fail(conn, plan_id)
    conn.execute('UPDATE plans SET active=? WHERE id=?', (1 if active else 0, plan_id))
    _done(conn)
    return _plan_dict(conn, _plan_row(conn, plan_id))


def list_plans(conn, *, include_inactive=False):
    rows = conn.execute('SELECT * FROM plans ORDER BY name COLLATE NOCASE, id').fetchall()
    return [_plan_dict(conn, r) for r in rows if include_inactive or r['active']]


def plan_by_name(conn, name):
    """El plan activo con ese nombre (para la línea de comandos)."""
    row = conn.execute('SELECT * FROM plans WHERE name=?', ((name or '').strip(),)).fetchone()
    if not row:
        raise Fail(f'No existe el plan "{name}". Créalo con: billar-license plan add')
    if not row['active']:
        raise Fail(f'El plan "{row["name"]}" está desactivado.')
    return _plan_dict(conn, row)


def _usable_plan(conn, plan_id, keep=None):
    """Plan para asignar: debe existir y estar activo (salvo el que el bar ya tiene)."""
    row = _plan_or_fail(conn, plan_id)
    if not row['active'] and plan_id != keep:
        raise Fail(f'El plan "{row["name"]}" está desactivado.')
    return row


def add_bar(conn, bar_id, name, install_id, *, contact_name='', phone='', plan_id=None,
            perpetual=False, notes=''):
    bar_id = (bar_id or '').strip().lower()
    name = (name or '').strip()
    if not bar_id or not name:
        raise Fail('El bar necesita un id y un nombre.')
    if not BAR_ID_RE.fullmatch(bar_id) or bar_id == 'nuevo':
        raise Fail('El id del bar no es válido. Usa letras minúsculas, números, guion o guion bajo, '
                   'sin espacios ni diagonales, por ejemplo "elcometa" (no se puede usar "nuevo").')
    install_id = clean_install_id(install_id)
    if conn.execute('SELECT 1 FROM bars WHERE id=?', (bar_id,)).fetchone():
        raise Fail(f'El bar "{bar_id}" ya existe.')
    if plan_id is not None:
        _usable_plan(conn, plan_id)
    conn.execute(
        'INSERT INTO bars(id,name,contact_name,phone,install_id,plan_id,perpetual,notes,created_at) '
        'VALUES(?,?,?,?,?,?,?,?,?)',
        (bar_id, name, contact_name.strip(), phone.strip(), install_id, plan_id,
         1 if perpetual else 0, notes, now_iso()))
    _done(conn)
    return _bar_dict(conn, bar_id)


def edit_bar(conn, bar_id, *, name, contact_name, phone, notes, plan_id, perpetual):
    bar = _row(conn, bar_id)
    name = (name or '').strip()
    if not name:
        raise Fail('El bar necesita un nombre.')
    if plan_id is not None:
        _usable_plan(conn, plan_id, keep=bar['plan_id'])
    conn.execute(
        'UPDATE bars SET name=?, contact_name=?, phone=?, notes=?, plan_id=?, perpetual=? WHERE id=?',
        (name, (contact_name or '').strip(), (phone or '').strip(), notes or '', plan_id,
         1 if perpetual else 0, bar_id))
    _done(conn)
    return _bar_dict(conn, bar_id)


def set_install(conn, bar_id, install_id):
    _row(conn, bar_id)
    conn.execute('UPDATE bars SET install_id=? WHERE id=?', (clean_install_id(install_id), bar_id))
    _done(conn)
    return _bar_dict(conn, bar_id)


def set_archived(conn, bar_id, archived):
    _row(conn, bar_id)
    conn.execute('UPDATE bars SET archived=? WHERE id=?', (1 if archived else 0, bar_id))
    _done(conn)
    return _bar_dict(conn, bar_id)


def parse_amount(text):
    """Texto de monto a centavos enteros; vacío es None."""
    t = (text or '').strip().replace('$', '').replace(',', '').replace(' ', '')
    if not t:
        return None
    if not re.fullmatch(r'\d{1,12}(\.\d{1,2})?', t):
        raise Fail('El monto no es válido. Escribe un número como 1500 o 1,500.50.')
    whole, _, frac = t.partition('.')
    cents = int(whole) * 100 + int((frac + '00')[:2])
    if cents > MAX_AMOUNT_CENTS:
        raise Fail(MAX_AMOUNT_MSG)
    return cents


def _active_bar(conn, bar_id):
    bar = _row(conn, bar_id)
    if bar['archived']:
        raise Fail('Este bar está archivado. Desarchívalo primero.')
    return bar


# ---------------------------------------------------------------- payments / codes

def _payment_by_nonce(conn, bar_id, nonce):
    row = conn.execute('SELECT * FROM payments WHERE bar_id=? AND nonce=?', (bar_id, nonce)).fetchone()
    return dict(row) if row else None


NO_PLAN_MSG = ('Este bar no tiene plan. Elige un plan o escribe los meses '
               '(un plan se crea en la pantalla Planes o con: billar-license plan add).')


def _register(conn, bar_id, months, method, amount_cents, note, nonce, plan_id=None, quantity=1):
    """Devuelve (pago, creado). Un nonce repetido devuelve el pago existente."""
    if nonce:
        existing = _payment_by_nonce(conn, bar_id, nonce)
        if existing:
            return existing, False
    bar = _active_bar(conn, bar_id)
    if bar['perpetual']:
        raise Fail('Este bar es sin vencimiento: no lleva pagos.')
    if not _is_int(quantity) or not 1 <= quantity <= MAX_MONTHS:
        raise Fail(f'La cantidad debe ser un número entero de 1 a {MAX_MONTHS}.')
    if months is not None and quantity != 1:
        raise Fail('Con meses explícitos la cantidad debe ser 1: usa el plan con cantidad, o los meses.')
    explicit_months = months is not None
    plan = None
    if plan_id is not None:
        plan = _usable_plan(conn, plan_id, keep=bar['plan_id'])
    elif months is None:
        plan = _plan_row(conn, bar['plan_id']) if bar['plan_id'] else None
        if not plan:
            raise Fail(NO_PLAN_MSG)
    if months is None:
        months = plan['months'] * quantity
    if amount_cents is None and plan is not None and not explicit_months:
        amount_cents = plan['price_cents'] * quantity
    if not _is_int(months) or not 1 <= months <= MAX_MONTHS:
        raise Fail(f'Los meses deben ser un número entero de 1 a {MAX_MONTHS}.')
    if method not in METHODS:
        raise Fail('Método de pago no válido.')
    if amount_cents is not None:
        if not isinstance(amount_cents, int) or isinstance(amount_cents, bool):
            raise Fail('El monto debe ser un número entero de centavos.')
        if amount_cents < 0:
            raise Fail('El monto no puede ser negativo.')
        if amount_cents > MAX_AMOUNT_CENTS:
            raise Fail(MAX_AMOUNT_MSG)
    now = today()
    paid_until = new_paid_until(bar['paid_until'], months, now)
    try:
        cur = conn.execute(
            'INSERT INTO payments(bar_id,date,months,method,amount_cents,note,paid_until_after,nonce,created_at,'
            'plan_id,plan_name) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (bar_id, now.isoformat(), months, method, amount_cents, note or '', paid_until, nonce or None,
             now_iso(), plan['id'] if plan else None, plan['name'] if plan else None))
    except sqlite3.IntegrityError:
        conn.rollback()
        existing = _payment_by_nonce(conn, bar_id, nonce) if nonce else None
        if existing:
            return existing, False
        raise
    conn.execute('UPDATE bars SET paid_until=? WHERE id=?', (paid_until, bar_id))
    _done(conn)
    return dict(conn.execute('SELECT * FROM payments WHERE id=?', (cur.lastrowid,)).fetchone()), True


def register_payment(conn, bar_id, *, plan_id=None, quantity=1, months=None, method, amount_cents=None,
                     note='', nonce=None):
    """Meses y monto salen del plan (el dado, o el del bar) salvo que se den explícitos."""
    return _register(conn, bar_id, months, method, amount_cents, note, nonce, plan_id, quantity)[0]


def issue_code(conn, bar_id, plan_name=None):
    bar = _active_bar(conn, bar_id)
    bar_plan = _plan_row(conn, bar['plan_id']) if bar['plan_id'] else None
    perpetual = bool(bar['perpetual'])
    paid_until = None if perpetual else bar['paid_until']
    if not perpetual and not paid_until:
        raise Fail('Este bar no tiene pagos registrados. Registra un pago primero.')
    payload = {
        'v': 1,
        'license_id': uuid.uuid4().hex,
        'bar_id': bar_id,
        'bar_name': bar['name'],
        'install_id': bar['install_id'],
        'plan': 'standard' if perpetual else (plan_name or (bar_plan['name'] if bar_plan else 'standard')),
        'issued_at': now_iso(),
        'paid_until': paid_until,
        'grace_days': 14,
        'readonly_days': 30,
    }
    if os.environ.get('BILLAR_LICENSE_TEST_FAIL_SIGN'):  # solo para pruebas
        raise Fail('falla simulada al firmar')
    try:
        code = _sign_and_verify(payload)
    except Fail:
        raise
    except Exception as exc:  # nunca incluir material de la llave en el mensaje
        raise Fail(f'No se pudo firmar el código ({type(exc).__name__}). Revisa la llave privada '
                   f'({key_path()}) y el archivo de llaves públicas ({public_keys_path()}). '
                   'Si ya registraste un pago, quedó guardado.')
    conn.execute('INSERT INTO licenses(license_id,bar_id,issued_at,paid_until,code) VALUES(?,?,?,?,?)',
                 (payload['license_id'], bar_id, payload['issued_at'], paid_until, code))
    _done(conn)
    return {'license_id': payload['license_id'], 'code': code, 'paid_until': paid_until,
            'issued_at': payload['issued_at']}


def _sign_and_verify(payload):
    key = load_private_key()
    code = core.sign(payload, private_b64(key))
    core.parse_and_verify(code, [pub_b64(key)])  # nunca entregar un código que no verifica
    system_keys = system_public_keys()
    if not system_keys:
        raise Fail('El sistema no tiene llave pública '
                   f'({public_keys_path()} está vacío): el sistema rechazaría este código. '
                   'No se emitió ningún código. Si ya registraste un pago, quedó guardado.')
    try:
        core.parse_and_verify(code, system_keys)
    except core.LicenseError:
        raise Fail('Tu llave privada no coincide con la llave pública del sistema '
                       f'({public_keys_path()}). No se emitió ningún código: el bar no podría usarlo. '
                       f'Revisa que usas la llave correcta ({key_path()}). Si ya registraste un pago, '
                       'quedó guardado; cuando esté corregido emite el código de nuevo.')
    return code


def pay_and_issue(conn, bar_id, *, plan_id=None, quantity=1, months=None, method, amount_cents=None,
                  note='', nonce=None):
    payment, created = _register(conn, bar_id, months, method, amount_cents, note, nonce, plan_id, quantity)
    if not created:  # envío repetido: no se firma otra vez
        row = conn.execute(
            'SELECT * FROM licenses WHERE bar_id=? AND paid_until=? ORDER BY issued_at DESC, rowid DESC LIMIT 1',
            (bar_id, payment['paid_until_after'])).fetchone()
        license_ = ({'license_id': row['license_id'], 'code': row['code'], 'paid_until': row['paid_until'],
                     'issued_at': row['issued_at']} if row else None)
        return {'payment': payment, 'license': license_, 'sign_error': None}
    license_ = None
    sign_error = None
    try:
        license_ = issue_code(conn, bar_id, plan_name=payment['plan_name'])
    except Fail as exc:
        sign_error = str(exc)
    return {'payment': payment, 'license': license_, 'sign_error': sign_error}


WRONG_INSTALL_MSG = 'Este código es para otro install ID. Usa «Reenviar código» para emitir uno nuevo.'


def code_install_id(code):
    """install_id que nombra el código (sin verificar la firma: no necesita la llave privada)."""
    try:
        part = ''.join((code or '').split()).removeprefix(core.PREFIX).split('.')[0]
        payload = json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))
        return payload.get('install_id')
    except (ValueError, AttributeError):
        return None


def publish_license(conn, license_id):
    lic = conn.execute('SELECT * FROM licenses WHERE license_id=?', (license_id,)).fetchone()
    if not lic:
        raise Fail('No existe esa licencia.')
    bar = _row(conn, lic['bar_id'])
    named = code_install_id(lic['code'])
    if named is not None and named != (bar['install_id'] or '').strip().lower():
        conn.execute('UPDATE licenses SET publish_error=? WHERE license_id=?', (WRONG_INSTALL_MSG, license_id))
        _done(conn)
        return False
    docker = os.environ.get('BILLAR_LICENSE_DOCKER', 'docker')
    error = None
    try:
        tag = f"{IMAGE}:{clean_install_id(bar['install_id'])}"
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'Dockerfile'), 'w') as f:
                f.write('FROM scratch\nCOPY code.txt /license/code.txt\n')
            with open(os.path.join(tmp, 'code.txt'), 'w') as f:
                f.write(lic['code'] + '\n')
            subprocess.run([docker, 'build', '-t', tag, tmp], check=True, capture_output=True, text=True)
            subprocess.run([docker, 'push', tag], check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or '').strip().splitlines()
        error = f'docker falló: {detail[-1] if detail else exc}'
    except (OSError, Fail) as exc:
        error = f'no se pudo publicar: {exc}'
    if error:
        conn.execute('UPDATE licenses SET publish_error=? WHERE license_id=?', (error, license_id))
    else:
        conn.execute('UPDATE licenses SET published_at=?, publish_error=NULL WHERE license_id=?',
                     (now_iso(), license_id))
    _done(conn)
    return error is None


# ---------------------------------------------------------------- queries

def _latest_license(conn, bar_id):
    return conn.execute('SELECT * FROM licenses WHERE bar_id=? ORDER BY issued_at DESC, rowid DESC LIMIT 1',
                        (bar_id,)).fetchone()


def _stage(lic):
    if not lic:
        return 'none', None
    stage, days = core.compute_stage(
        payload={'paid_until': lic['paid_until'], 'grace_days': 14, 'readonly_days': 30},
        today=today(), first_unlicensed=None)
    return stage, days


def _needs_code(bar, lic):
    if bar['archived']:
        return False
    if lic and code_install_id(lic['code']) not in (None, bar['install_id']):
        return True  # el último código es de un install anterior
    if bar['perpetual']:
        return not (lic and lic['paid_until'] is None)
    if bar['paid_until']:
        return not (lic and lic['paid_until'] == bar['paid_until'])
    return False


def _last_payment(conn, bar_id):
    row = conn.execute('SELECT * FROM payments WHERE bar_id=? ORDER BY id DESC LIMIT 1', (bar_id,)).fetchone()
    return dict(row) if row else None


def _plan_name(conn, plan_id):
    row = _plan_row(conn, plan_id) if plan_id else None
    return row['name'] if row else None


def list_bars(conn, *, include_archived=False):
    out = []
    for bar in conn.execute('SELECT * FROM bars'):
        if bar['archived'] and not include_archived:
            continue
        lic = _latest_license(conn, bar['id'])
        stage, days = _stage(lic)
        out.append({
            'id': bar['id'], 'name': bar['name'], 'plan_id': bar['plan_id'],
            'plan_name': _plan_name(conn, bar['plan_id']), 'paid_until': bar['paid_until'],
            'perpetual': bool(bar['perpetual']), 'stage': stage, 'stage_label': STAGE_LABELS[stage],
            'days_left': days, 'last_payment': _last_payment(conn, bar['id']),
            'needs_code': _needs_code(bar, lic), 'archived': bool(bar['archived']),
        })

    def sort_key(b):
        if b['stage'] == 'ok':
            return (STAGE_RANK['ok'], 1 if b['perpetual'] else 0, b['paid_until'] or '', b['name'])
        return (STAGE_RANK[b['stage']], 0, '', b['name'])

    out.sort(key=sort_key)
    return out


def get_bar(conn, bar_id):
    bar = _row(conn, bar_id)
    lic = _latest_license(conn, bar_id)
    stage, days = _stage(lic)
    data = dict(bar)
    data['plan_name'] = _plan_name(conn, bar['plan_id'])
    data['perpetual'] = bool(bar['perpetual'])
    data['archived'] = bool(bar['archived'])
    data['payments'] = [dict(r) for r in conn.execute(
        'SELECT * FROM payments WHERE bar_id=? ORDER BY id DESC', (bar_id,))]
    data['licenses'] = [dict(r) for r in conn.execute(
        'SELECT * FROM licenses WHERE bar_id=? ORDER BY issued_at DESC, rowid DESC', (bar_id,))]
    data.update(stage=stage, stage_label=STAGE_LABELS[stage], days_left=days,
                needs_code=_needs_code(bar, lic))
    return data


def whatsapp_url(phone, bar_name, code, paid_until):
    digits = re.sub(r'\D', '', phone or '')
    if len(digits) == 10:
        digits = '52' + digits
    elif not (len(digits) == 12 and digits.startswith('52')):
        return None
    text = (f"Licencia de {bar_name}, pagada hasta {paid_until or 'sin vencimiento'}:\n{code}\n"
            "Pégala en Configuración → Licencia.")
    return f'https://wa.me/{digits}?text={quote(text, safe="")}'


# ---------------------------------------------------------------- backup

DATA_FILES = ['licenses.db', 'registry-export.json']


GIT_TIMEOUT = 15        # segundos, comandos locales
GIT_PUSH_TIMEOUT = 60   # segundos, push


def _git(folder, *args):
    """Corre git sin terminal: nunca pregunta contraseña y nunca se cuelga."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    env.setdefault('GIT_SSH_COMMAND', 'ssh -o BatchMode=yes')
    timeout = GIT_PUSH_TIMEOUT if args and args[0] == 'push' else GIT_TIMEOUT
    try:
        return subprocess.run(['git', '-C', folder, *args], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args, 124, '', f'git tardó más de {timeout} s y se canceló (¿pide contraseña o no hay red?).')
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, '', f'no se pudo correr git: {exc}')


def backup_status(folder):
    if not os.path.exists(os.path.join(folder, '.git')):
        return 'no-git'
    res = _git(folder, 'status', '--porcelain', '--', *DATA_FILES)
    if res.returncode != 0:
        return 'no-git'
    if res.stdout.strip():
        return 'dirty'
    ahead = _git(folder, 'rev-list', '--count', '@{u}..HEAD')
    if ahead.returncode != 0 or ahead.stdout.strip() != '0':
        return 'dirty'  # commits sin subir, o sin remoto configurado
    return 'clean'


def backup(folder):
    if backup_status(folder) == 'no-git':
        return False, 'La carpeta no es un repositorio git.'
    log = []

    def run(*args):
        res = _git(folder, *args)
        log.append((res.stdout + res.stderr).strip())
        return res

    files = [f for f in DATA_FILES if os.path.exists(os.path.join(folder, f))]
    if run('add', *files).returncode != 0:
        return False, '\n'.join(filter(None, log))
    if run('diff', '--cached', '--quiet').returncode != 0:  # hay cambios por guardar
        msg = f"Licencias: respaldo {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        if run('commit', '-m', msg).returncode != 0:
            return False, '\n'.join(filter(None, log))
    ok = run('push').returncode == 0
    return ok, '\n'.join(filter(None, log))
