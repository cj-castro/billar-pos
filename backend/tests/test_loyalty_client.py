"""frequenteasy HTTP client against the in-memory fake (Task 2).

Refuses to run unless DATABASE_URL names a database containing "scratch".
The fake runs on 127.0.0.1 only; no real network host is called.

    FLASK_APP=wsgi.py python -m tests.test_loyalty_client
"""
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402
from app.dev import fake_frequenteasy  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.setting import Setting  # noqa: E402
from app.services import loyalty_client as lc  # noqa: E402

KEY = 'sk_test_SECRET_KEY_123'
passed = failed = 0


def check(label, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}" + (f"  -- {detail}" if detail else ''))
    else:
        failed += 1
        print(f"FAIL  {label}" + (f"  -- {detail}" if detail else ''))


def raises(exc, fn):
    try:
        fn()
    except exc as e:
        return e
    except Exception as e:  # wrong type
        return None
    return None


import logging  # noqa: E402
logging.getLogger('werkzeug').setLevel(logging.ERROR)

fake = fake_frequenteasy.create_app(KEY)
fake.add_reward('r1', '2x1 en cerveza')
fake.add_reward('r2', 'Hora gratis')
server = make_server('127.0.0.1', 0, fake, threaded=True)
base = f'http://127.0.0.1:{server.server_port}'
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()

client = lc.Client(base, KEY)
captured = []  # every exception raised, to scan for the key

# 2.1 rewards
rw = client.rewards()
check('2.1 rewards list', [r['id'] for r in rw] == ['r1', 'r2'] and rw[0]['titulo'] == '2x1 en cerveza' and rw[0]['activa'] is True, str(rw))

# 2.2 lookup ok
cid = fake.add_canje('1234', 'r1', 'Ana')
lk = client.lookup('1234')
check('2.2 lookup ok', lk['id'] == cid and lk['estado'] == 'pendiente' and lk['cliente']['nombre'] == 'Ana'
      and lk['recompensa']['titulo'] == '2x1 en cerveza', str(lk))

# 2.3 bad PIN
e = raises(lc.FrequenteasyError, lambda: client.lookup('0000'))
check('2.3 bad PIN -> PIN_NO_ENCONTRADO 404', e is not None and e.code == 'PIN_NO_ENCONTRADO' and e.status == 404 and e.message)
captured.append(e)

# 2.4 bad key
bad = lc.Client(base, 'wrong_key_ZZZ')
e = raises(lc.FrequenteasyError, bad.rewards)
check('2.4 bad key -> 401', e is not None and e.status == 401, str(e))
captured.append(e)

# 2.5 aplicar idempotency
r1 = client.apply(cid, 'T-1')
r2 = client.apply(cid, 'T-1')
check('2.5a aplicar same ref twice ok', r1['estado'] == 'aplicado' and r2['estado'] == 'aplicado' and fake.state(cid) == 'aplicado')
e = raises(lc.FrequenteasyError, lambda: client.apply(cid, 'T-2'))
check('2.5b aplicar different ref -> 409 YA_APLICADO', e is not None and e.status == 409 and e.code == 'YA_APLICADO')
captured.append(e)

# 2.6 liberar / consumir
client.release(cid)
check('2.6a liberar -> pendiente', fake.state(cid) == 'pendiente')
check('2.6b liberar idempotent', client.release(cid)['estado'] == 'pendiente')
client.apply(cid, 'T-3')
check('2.6c consumir -> consumido', client.consume(cid)['estado'] == 'consumido' and fake.state(cid) == 'consumido')
check('2.6d consumir idempotent', client.consume(cid)['estado'] == 'consumido')
e = raises(lc.FrequenteasyError, lambda: client.release(cid))
check('2.6e liberar after consumir -> 409', e is not None and e.status == 409)
captured.append(e)
cid2 = fake.add_canje('5555', 'r2', 'Beto', estado='expirado')
e = raises(lc.FrequenteasyError, lambda: client.apply(cid2, 'T-9'))
check('2.6f aplicar expired -> NO_PENDIENTE', e is not None and e.status == 409 and e.code == 'NO_PENDIENTE')

# 2.7 failures
fake.fail_mode = '500'
e = raises(lc.FrequenteasyDown, client.rewards)
check('2.7a 500 -> FrequenteasyDown', e is not None)
captured.append(e)
fake.fail_mode = 'slow'
t0 = time.monotonic()
e = raises(lc.FrequenteasyDown, client.rewards)
dt = time.monotonic() - t0
check('2.7b slow -> FrequenteasyDown within 5 s', e is not None and dt <= 5.0, f'{dt:.2f}s')
captured.append(e)
fake.fail_mode = None
check('2.7c fake recovers', len(client.rewards()) == 2)

# 2.9 rate limit (own key window; PINs are bad)
limited = None
for i in range(12):
    e = raises(lc.FrequenteasyError, lambda: client.lookup(f'9{i:03d}'))
    if e is not None and e.status == 429:
        limited = e
        break
check('2.9 429 DEMASIADOS_INTENTOS after 10 bad PINs', limited is not None and limited.code == 'DEMASIADOS_INTENTOS' and i == 9, f'i={i}')  # 1 bad PIN in 2.3 + 9 here

# 2.7e fail_mode 'down' drops the connection
fake.fail_mode = 'down'
e = raises(lc.FrequenteasyDown, client.rewards)
check('2.7e fail_mode down -> FrequenteasyDown', e is not None)
fake.fail_mode = None

# 2.11 every id in a path is one escaped segment (a '/' or '?' never changes the route)
class _Rec:
    status_code = 200

    def json(self):
        return {}


seen = []
rec = lc.Client(base, KEY)
rec._session.request = lambda method, url, **kw: (seen.append(url), _Rec())[1]
rec.apply('a/b?c#d', 'T1')
rec.release('a/b?c#d')
rec.consume('a/b?c#d')
rec.lookup('12/45?')
check('2.11 canje id and PIN are URL-quoted in every path',
      seen == [f'{base}/canjes/a%2Fb%3Fc%23d/aplicar', f'{base}/canjes/a%2Fb%3Fc%23d/liberar',
               f'{base}/canjes/a%2Fb%3Fc%23d/consumir', f'{base}/canjes/por-pin/12%2F45%3F'], str(seen))

# 2.7d down: server stopped
server.shutdown()
server.server_close()
e = raises(lc.FrequenteasyDown, client.rewards)
check('2.7d server down -> FrequenteasyDown', e is not None)
captured.append(e)

# 2.8 key never leaks
check('2.8a key not in any exception str', all(x is not None and KEY not in str(x) and KEY not in repr(x) for x in captured))
check('2.8b key not in repr(Client)', KEY not in repr(client) and KEY not in str(client))

# client_from_settings
app = create_app()
with app.app_context():
    keys = ('loyalty.base_url', 'loyalty.api_key')
    saved = {k: (db.session.get(Setting, k)) for k in keys}
    saved_vals = {k: (v.value if v else None) for k, v in saved.items()}

    def put(k, val):
        row = db.session.get(Setting, k)
        if row is None:
            db.session.add(Setting(key=k, value=val))
        else:
            row.value = val
        db.session.commit()

    try:
        put('loyalty.base_url', '')
        put('loyalty.api_key', '')
        e = raises(lc.FrequenteasyError, lc.client_from_settings)
        check('2.10a empty settings -> NO_CONFIGURADO', e is not None and e.code == 'NO_CONFIGURADO' and e.status == 0)
        put('loyalty.base_url', 'http://127.0.0.1:9')
        e = raises(lc.FrequenteasyError, lc.client_from_settings)
        check('2.10b only url -> NO_CONFIGURADO', e is not None and e.code == 'NO_CONFIGURADO')
        put('loyalty.api_key', KEY)
        c = lc.client_from_settings()
        check('2.10c both set -> Client', isinstance(c, lc.Client) and c.base_url == 'http://127.0.0.1:9' and KEY not in repr(c))
    finally:
        for k in keys:
            row = db.session.get(Setting, k)
            if saved_vals[k] is None:
                if row is not None:
                    db.session.delete(row)
            elif row is not None:
                row.value = saved_vals[k]
        db.session.commit()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
