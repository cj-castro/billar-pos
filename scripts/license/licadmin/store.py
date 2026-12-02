"""Base de datos SQLite de licencias (corre en la Mac del dueño)."""
import json
import os
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS bars (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    contact_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    install_id TEXT NOT NULL,
    plan TEXT NOT NULL DEFAULT 'standard',
    perpetual INTEGER NOT NULL DEFAULT 0,
    paid_until TEXT,
    notes TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    months INTEGER NOT NULL,
    price_cents INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    bar_id TEXT NOT NULL REFERENCES bars(id),
    date TEXT NOT NULL,
    months INTEGER NOT NULL,
    method TEXT NOT NULL,
    amount_cents INTEGER,
    note TEXT NOT NULL DEFAULT '',
    paid_until_after TEXT NOT NULL,
    nonce TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (bar_id, nonce)
);
CREATE TABLE IF NOT EXISTS licenses (
    license_id TEXT PRIMARY KEY,
    bar_id TEXT NOT NULL REFERENCES bars(id),
    issued_at TEXT NOT NULL,
    paid_until TEXT,
    code TEXT NOT NULL,
    published_at TEXT,
    publish_error TEXT
);
"""


def db_path():
    return os.environ.get('BILLAR_LICENSE_DB') or os.path.expanduser('~/billar-licenses/licenses.db')


def now_iso():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _import_registry(conn, reg_path):
    with open(reg_path, encoding='utf-8') as f:
        reg = json.load(f)
    stamp = now_iso()
    with conn:
        for bar_id, bar in (reg.get('bars') or {}).items():
            conn.execute(
                'INSERT INTO bars(id,name,install_id,plan,perpetual,paid_until,created_at) VALUES(?,?,?,?,?,?,?)',
                (bar_id, bar['name'], bar['install_id'], bar.get('plan') or 'standard',
                 1 if bar.get('perpetual') else 0, bar.get('paid_until'), stamp))
            for p in bar.get('payments') or []:
                conn.execute(
                    'INSERT INTO payments(bar_id,date,months,method,note,paid_until_after,created_at) '
                    'VALUES(?,?,?,?,?,?,?)',
                    (bar_id, p['date'], p['months'], p['method'], p.get('note') or '',
                     p['paid_until_after'], stamp))
            for lic in bar.get('licenses') or []:
                conn.execute(
                    'INSERT INTO licenses(license_id,bar_id,issued_at,paid_until,code) VALUES(?,?,?,?,?)',
                    (lic['license_id'], bar_id, lic['issued_at'], lic.get('paid_until'), lic['code']))
    os.replace(reg_path, reg_path + '.imported')


def _add_missing_columns(conn):
    """Bases creadas antes de los planes: agrega las columnas nuevas sin tocar los datos."""
    wanted = {
        'bars': [('plan_id', 'INTEGER REFERENCES plans(id)')],
        'payments': [('plan_id', 'INTEGER'), ('plan_name', 'TEXT')],
    }
    for table, cols in wanted.items():
        have = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
        for name, decl in cols:
            if name not in have:
                conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {decl}')
    conn.commit()


def open_db(path=None):
    path = path or db_path()
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    existed = os.path.exists(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    conn.executescript(SCHEMA)
    _add_missing_columns(conn)
    reg_path = os.path.join(folder, 'registry.json')
    if not existed and os.path.exists(reg_path):
        try:
            _import_registry(conn, reg_path)
        except BaseException:
            # Sin base a medias: la importación se reintenta en el próximo arranque.
            conn.close()
            for suffix in ('', '-journal'):
                if os.path.exists(path + suffix):
                    os.unlink(path + suffix)
            raise
    return conn
