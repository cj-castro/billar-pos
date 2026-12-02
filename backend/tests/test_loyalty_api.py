"""Loyalty API (Task 5): owner settings/links/review routes and the manager's
ticket routes, against the real fake frequenteasy on 127.0.0.1.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Cleans up its own rows. Run (inside the backend image):

    FLASK_APP=wsgi.py python -m tests.test_loyalty_api
"""
import json
import logging
import os
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402
from app.dev import fake_frequenteasy  # noqa: E402
from app.extensions import db, socketio  # noqa: E402
from app.models.audit import AuditLog  # noqa: E402
from app.models.loyalty import (LoyaltyOutbox, LoyaltyRewardLink,  # noqa: E402
                                TicketLoyaltyRedemption)
from app.models.menu import MenuCategory, MenuItem  # noqa: E402
from app.models.setting import Setting  # noqa: E402
from app.models.ticket import Ticket  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import loyalty_client, loyalty_svc  # noqa: E402

API = '/api/v1'
KEY = 'sk_test_T5_SECRET_KEY_9f3a'
MGR_PIN = os.environ.get('MANAGER_PIN', '5678')
passed = failed = 0


def check(label, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}" + (f"  -- {detail}" if detail else ''))
    else:
        failed += 1
        print(f"FAIL  {label}" + (f"  -- {detail}" if detail else ''))


logging.getLogger('werkzeug').setLevel(logging.ERROR)
fake = fake_frequenteasy.create_app(KEY)
server = make_server('127.0.0.1', 0, fake, threaded=True)
BASE = f'http://127.0.0.1:{server.server_port}'
threading.Thread(target=server.serve_forever, daemon=True).start()

app = create_app()
app.config['TESTING'] = True
client = app.test_client()

bodies = []          # every response body of this test, scanned for the key at the end
emitted = []         # every socket event
_orig_emit = socketio.emit
socketio.emit = lambda *a, **kw: emitted.append((a, kw))


def call(method, path, headers, body=None):
    kw = {'headers': headers}
    if body is not None:
        kw['json'] = body
    r = getattr(client, method)(f'{API}{path}', **kw)
    bodies.append(r.get_data(as_text=True))
    return r


with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    mgr = User.query.filter_by(role='MANAGER', is_active=True).first()
    waiter = User.query.filter_by(role='WAITER', is_active=True).first()

    def tok(u):
        return {'Authorization': 'Bearer ' + create_access_token(
            identity=u.id, additional_claims={'role': u.role, 'name': u.name})}
    HA, HM, HW = tok(adm), tok(mgr), tok(waiter)
    tag = f'T5-{uuid.uuid4().hex[:6]}'
    ticket_ids, menu_ids, cat_ids = [], [], []
    RB = f'{tag}-beer'

    def clear_attempts():
        db.session.rollback()
        db.session.execute(text("DELETE FROM audit_log WHERE action IN"
                                " ('LOYALTY_PIN_WRONG','LOYALTY_LOOKUP_DOWN')"))
        db.session.commit()

    def new_ticket():
        t = Ticket(status='OPEN', opened_by=adm.id, ticket_type='EXPRESS')
        db.session.add(t)
        db.session.commit()
        ticket_ids.append(t.id)
        return t.id

    def add(tid, menu_id):
        r = call('post', f'/tickets/{tid}/items', HA, {'menu_item_id': menu_id, 'quantity': 1})
        assert r.status_code in (200, 201), r.get_data(as_text=True)
        return r.get_json()['id']

    def audit_rows(action):
        db.session.rollback()
        return AuditLog.query.filter_by(action=action).all()

    try:
        clear_attempts()
        db.session.execute(text("DELETE FROM settings WHERE key LIKE 'loyalty.%'"))
        cat = MenuCategory(name=f'{tag} Cervezas', routing='BAR')
        cat_free = MenuCategory(name=f'{tag} Sin productos', routing='BAR')
        db.session.add_all([cat, cat_free])
        db.session.flush()
        beer = MenuItem(category_id=cat.id, name=f'ZZ {tag} Cerveza', price_cents=6000)
        snack = MenuItem(category_id=cat.id, name=f'ZZ {tag} Papas', price_cents=4000)
        db.session.add_all([beer, snack])
        if not db.session.execute(text("SELECT 1 FROM cash_sessions WHERE status = 'OPEN'")).scalar():
            db.session.execute(text(
                "INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at)"
                " VALUES (gen_random_uuid()::text, CURRENT_DATE, 'OPEN', 0, :u, now())"), {'u': adm.id})
        db.session.commit()
        BEER, SNACK, CAT_FREE = beer.id, snack.id, cat_free.id
        menu_ids += [BEER, SNACK]
        cat_ids += [cat.id, CAT_FREE]
        fake.add_reward(RB, '1 cerveza gratis')
        t_dis = new_ticket()

        # ── 5.2 MANAGER on the owner routes -> 403 ──────────────────────────
        owner_calls = [
            ('get', '/loyalty/settings', None), ('put', '/loyalty/settings', {'enabled': False}),
            ('post', '/loyalty/test', None),
            ('put', f'/loyalty/rewards/{RB}', {'kind': 'POOL', 'free_minutes': 5}),
            ('delete', f'/loyalty/rewards/{RB}', None), ('get', '/loyalty/review', None),
            ('post', '/loyalty/review/x/resolve', {'note': 'n'}),
        ]
        codes = [call(m, p, HM, b).status_code for m, p, b in owner_calls]
        check('5.2 MANAGER on every owner route -> 403', codes == [403] * len(owner_calls), str(codes))
        codes = [call(m, p, HW, b).status_code for m, p, b in owner_calls]
        check('5.2 WAITER on every owner route -> 403', codes == [403] * len(owner_calls), str(codes))
        r = call('get', '/loyalty/rewards', HW)
        check('5.2 WAITER on the reward list -> 403', r.status_code == 403)
        r = call('get', '/loyalty/notices', HW)
        check('5.2 WAITER on the reward notices -> 403', r.status_code == 403)
        r = call('post', f'/loyalty/rewards/{RB}/ack', HM)
        check('5.2 MANAGER cannot accept a renamed reward -> 403', r.status_code == 403)
        r = call('get', '/loyalty/notices', HM)
        check('5.2 disabled: notices are empty, not an error', r.status_code == 200
              and r.get_json()['count'] == 0, r.get_data(as_text=True))

        # ── 5.3 WAITER on the ticket loyalty routes -> 403 (before disabled) ─
        t_calls = [
            ('post', f'/tickets/{t_dis}/loyalty/lookup', {'pin': '111111'}),
            ('post', f'/tickets/{t_dis}/loyalty', {'pin': '111111'}),
            ('patch', f'/tickets/{t_dis}/loyalty/x', {'line_item_id': 'y'}),
            ('delete', f'/tickets/{t_dis}/loyalty/x', None),
        ]
        codes = [call(m, p, HW, b).status_code for m, p, b in t_calls]
        check('5.3 WAITER on the ticket loyalty routes -> 403', codes == [403] * 4, str(codes))

        # ── 5.9 disabled: 409 everywhere except the owner settings ──────────
        codes = [call(m, p, HM, b) for m, p, b in t_calls]
        check('5.9 disabled: manager ticket routes -> 409 LOYALTY_DISABLED',
              all(r.status_code == 409 and r.get_json()['error'] == 'LOYALTY_DISABLED' for r in codes),
              str([r.status_code for r in codes]))
        codes = [call(m, p, HA, b) for m, p, b in owner_calls
                 if p not in ('/loyalty/settings', '/loyalty/test') and 'review' not in p]
        check('5.9 disabled: owner rewards and links -> 409 LOYALTY_DISABLED',
              all(r.status_code == 409 and r.get_json()['error'] == 'LOYALTY_DISABLED' for r in codes),
              str([r.status_code for r in codes]))
        r = call('get', '/loyalty/settings', HA)
        check('5.9 disabled: owner settings still work',
              r.status_code == 200 and r.get_json() == {'enabled': False, 'base_url': '',
                                                         'api_key_set': False}, r.get_data(as_text=True))
        r = call('get', '/loyalty/review', HA)
        check('5.9 disabled: the owner can still list review cases', r.status_code == 200)
        r = call('get', f'/tickets/{t_dis}', HA)
        check('5.9 GET ticket carries loyalty_enabled false', r.get_json().get('loyalty_enabled') is False)
        check('5.9 disabled: nothing was written', LoyaltyRewardLink.query.count() == 0)

        # ── 5.1 owner settings round trip; the key never comes back ─────────
        emitted.clear()
        r = call('put', '/loyalty/settings', HA, {'base_url': 'http://evil.example.com', 'api_key': KEY})
        check('5.1 plain http to a real host refused', r.status_code == 422
              and r.get_json()['error'] == 'URL_INVALIDA')
        r = call('put', '/loyalty/settings', HA, {'base_url': 'http://localhost.evil.com'})
        check('5.1 http://localhost.evil.com refused', r.status_code == 422)
        r = call('put', '/loyalty/settings', HA, {'enabled': True})
        check('5.1 enabling before address and key are saved -> 422 NO_CONFIGURADO',
              r.status_code == 422 and r.get_json()['error'] == 'NO_CONFIGURADO')
        r = call('put', '/loyalty/settings', HA, {'base_url': BASE + '/', 'api_key': KEY})
        j = r.get_json()
        check('5.1 save address + key', r.status_code == 200 and j == {
            'enabled': False, 'base_url': BASE, 'api_key_set': True}, str(j))
        r = call('put', '/loyalty/settings', HA, {'api_key': '', 'enabled': True})
        check('5.1 empty api_key keeps the old one, enable', r.status_code == 200
              and r.get_json()['enabled'] is True and r.get_json()['api_key_set'] is True)
        db.session.rollback()
        check('5.1 stored key unchanged', db.session.get(Setting, 'loyalty.api_key').value == KEY)
        r = call('get', '/loyalty/settings', HA)
        check('5.1 GET settings: no key in the body', r.status_code == 200 and 'api_key' not in
              r.get_json() and r.get_json()['api_key_set'] is True)
        r = call('put', '/loyalty/settings', HA, {'api_key': 'has space'})
        check('5.1 key with spaces refused', r.status_code == 422)
        r = call('get', '/settings/loyalty.api_key', HA)
        check('5.8 generic GET of the key -> 403', r.status_code == 403)
        codes = [call('get', f'/settings/loyalty.{k}', h).status_code
                 for k in ('base_url', 'enabled', 'rewards_cache', 'rewards_checked_at') for h in (HW, HM, HA)]
        check('5.8 generic GET of any loyalty.* (address, cache...) -> 403 for every role',
              codes == [403] * 12, str(codes))
        r = call('put', '/settings/loyalty.base_url', HA, {'value': 'https://x.test'})
        check('5.8 generic PUT of loyalty.* -> 403', r.status_code == 403)
        check('5.8 no socket event was emitted by the loyalty settings routes or the generic refusal',
              not [e for e in emitted if 'loyalty' in json.dumps(e, default=str) or KEY in json.dumps(e, default=str)],
              str(emitted))
        s_rows = [a for a in audit_rows('LOYALTY_SETTINGS_CHANGED')]
        check('5.1 settings audit rows exist and never hold the key',
              len(s_rows) >= 2 and not any(KEY in json.dumps([a.before_state, a.after_state]) for a in s_rows))

        # ── owner: test connection, rewards, links ──────────────────────────
        r = call('post', '/loyalty/test', HA)
        check('5.1 test connection ok', r.get_json() == {'ok': True, 'rewards_count': 1}, str(r.get_json()))
        r = call('get', '/loyalty/rewards', HA)
        j = r.get_json()
        check('5.1 rewards list: from frequenteasy, no link yet', r.status_code == 200 and j == [{
            'reward_id': RB, 'title': '1 cerveza gratis', 'active': True,
            'exists_in_frequenteasy': True, 'link': None, 'stale': False,
            'renamed_from': None}], str(j))
        r = call('put', f'/loyalty/rewards/{RB}', HA, {'kind': 'PRODUCT', 'pct': 100,
                                                         'item_ids': [BEER]})
        check('5.1 link a reward (title from frequenteasy copy)', r.status_code == 200
              and r.get_json()['title'] == '1 cerveza gratis' and r.get_json()['kind'] == 'PRODUCT',
              r.get_data(as_text=True))
        r = call('put', f'/loyalty/rewards/{RB}', HA, {'kind': 'PRODUCT', 'pct': 0, 'item_ids': [BEER]})
        check('5.1 a bad link -> 422 LINK_INVALIDO', r.status_code == 422
              and r.get_json()['error'] == 'LINK_INVALIDO')
        fake.fail_mode = '500'
        r = call('get', '/loyalty/rewards', HA)
        j = r.get_json()
        fake.fail_mode = None
        check('5.1 frequenteasy down: cached list with stale true and the link',
              r.status_code == 200 and j[0]['stale'] is True and j[0]['link']['reward_id'] == RB, str(j))
        r = call('post', '/loyalty/test', HA)
        check('5.1 test connection ok again', r.get_json()['ok'] is True)
        fake.fail_mode = '500'
        r = call('post', '/loyalty/test', HA)
        fake.fail_mode = None
        check('5.1 test while down -> ok false + message', r.status_code == 200
              and r.get_json()['ok'] is False and r.get_json()['message'])

        # menu category linked to a PRODUCT reward cannot be deleted
        RC = f'{tag}-cat'
        r = call('put', f'/loyalty/rewards/{RC}', HA, {'title': 'Categoría', 'kind': 'PRODUCT',
                                                         'amount_cents': 1000, 'category_id': CAT_FREE})
        check('5.10 link by category', r.status_code == 200, r.get_data(as_text=True))
        r = call('delete', f'/menu/categories/{CAT_FREE}', HA)
        check('5.10 deleting a linked category -> 409 with the reward title',
              r.status_code == 409 and r.get_json()['message']
              == 'Esta categoría está ligada a la recompensa «Categoría» de frequenteasy.',
              r.get_data(as_text=True))
        r = call('delete', f'/loyalty/rewards/{RC}', HA)
        check('5.10 unlink', r.status_code == 200)
        r = call('delete', f'/menu/categories/{CAT_FREE}', HA)
        check('5.10 after unlinking the category deletes', r.status_code == 200)
        r = call('delete', f'/loyalty/rewards/{RC}', HA)
        check('5.1 unlink twice -> 404', r.status_code == 404)

        # ── 5.18 clear links, notices, managers read only ───────────────────
        r = call('get', '/loyalty/rewards', HA)
        row = next(x for x in r.get_json() if x['reward_id'] == RB)
        check('5.18 a product link names its items', row['link']['products'] == f'ZZ {tag} Cerveza'
              and row['renamed_from'] is None, str(row))
        r = call('get', '/loyalty/rewards', HM)
        row_m = next((x for x in r.get_json() if x['reward_id'] == RB), None) if r.status_code == 200 else None
        check('5.18 a manager can read the reward list', r.status_code == 200 and row_m is not None
              and row_m['link']['products'] == f'ZZ {tag} Cerveza', r.get_data(as_text=True)[:200])
        codes = [call('put', f'/loyalty/rewards/{RB}', HM, {'kind': 'POOL', 'free_minutes': 5}).status_code,
                 call('delete', f'/loyalty/rewards/{RB}', HM).status_code]
        check('5.18 a manager still cannot change or remove a link', codes == [403, 403], str(codes))

        RN, RI, RG = f'{tag}-new', f'{tag}-inactive', f'{tag}-gone'
        db.session.rollback()
        checked0 = loyalty_svc.reward_notices()['checked_at']
        fake.add_reward(RN, 'Hamburguesa gratis')
        fake.add_reward(RI, 'Promo pausada', activa=False)
        fake.add_reward(RB, '1 hamburguesa gratis')
        r = call('put', f'/loyalty/rewards/{RG}', HA, {'title': 'Ya no existe', 'kind': 'POOL',
                                                         'free_minutes': 10})
        check('5.18 link a reward frequenteasy does not list', r.status_code == 200)
        n = call('get', '/loyalty/notices', HM).get_json()
        check('5.18 notices come from the saved copy only (no live call yet)',
              [x['reward_id'] for x in n['unlinked']] == [] and n['renamed'] == []
              and [x['reward_id'] for x in n['gone']] == [RG], str(n))
        cache0 = loyalty_svc.cached_rewards()
        fake.fail_mode = '500'
        ok = loyalty_svc.refresh_rewards_cache()
        fake.fail_mode = None
        db.session.rollback()
        check('5.18 hourly check while frequenteasy is down: False, copy kept',
              ok is False and loyalty_svc.reward_notices()['checked_at'] == checked0
              and loyalty_svc.cached_rewards() == cache0)
        key_row = db.session.get(Setting, 'loyalty.api_key')
        key_row.value = 'wrong-key'
        db.session.commit()
        ok = loyalty_svc.refresh_rewards_cache()
        db.session.rollback()
        key_row = db.session.get(Setting, 'loyalty.api_key')
        key_row.value = KEY
        db.session.commit()
        check('5.18 hourly check with a refused key (401): False, copy kept',
              ok is False and loyalty_svc.reward_notices()['checked_at'] == checked0
              and loyalty_svc.cached_rewards() == cache0)
        ok = loyalty_svc.refresh_rewards_cache()
        db.session.rollback()
        check('5.18 hourly check saves the list', ok is True)
        r = call('get', '/loyalty/notices', HM)
        n = r.get_json()
        check('5.18 notices: new unlinked (not the inactive one), renamed, gone',
              r.status_code == 200 and n['unlinked'] == [{'reward_id': RN, 'title': 'Hamburguesa gratis'}]
              and n['renamed'] == [{'reward_id': RB, 'old': '1 cerveza gratis', 'new': '1 hamburguesa gratis'}]
              and n['gone'] == [{'reward_id': RG, 'title': 'Ya no existe'}]
              and n['count'] == 3 and n['checked_at'] and n['checked_at'] != checked0, str(n))
        r = call('get', '/loyalty/rewards', HA)
        row = next(x for x in r.get_json() if x['reward_id'] == RB)
        check('5.18 the list shows the old name of a renamed reward',
              row['title'] == '1 hamburguesa gratis' and row['renamed_from'] == '1 cerveza gratis', str(row))
        r = call('post', f'/loyalty/rewards/{RB}/ack', HA)
        n = call('get', '/loyalty/notices', HA).get_json()
        check('5.18 the owner accepts the new name: no longer renamed',
              r.status_code == 200 and r.get_json()['title'] == '1 hamburguesa gratis'
              and n['renamed'] == [] and n['count'] == 2, str(n))
        check('5.18 accepting a name writes an audit row', len(audit_rows('LOYALTY_LINK_NAME_OK')) == 1)
        r = call('post', f'/loyalty/rewards/{RN}/ack', HA)
        check('5.18 accepting a reward with no link -> 404', r.status_code == 404)
        fake.add_reward(RB, '1 cerveza gratis')
        loyalty_svc.refresh_rewards_cache()
        n = call('get', '/loyalty/notices', HA).get_json()
        check('5.18 renamed back in frequenteasy: renamed again', [x['reward_id'] for x in n['renamed']] == [RB])
        r = call('put', f'/loyalty/rewards/{RB}', HA, {'kind': 'PRODUCT', 'pct': 100, 'item_ids': [BEER]})
        n = call('get', '/loyalty/notices', HA).get_json()
        check('5.18 saving the link takes the current name', r.status_code == 200
              and r.get_json()['title'] == '1 cerveza gratis' and n['renamed'] == [], str(n))
        fake.remove_reward(RN)
        fake.remove_reward(RI)
        call('delete', f'/loyalty/rewards/{RG}', HA)
        loyalty_svc.refresh_rewards_cache()
        n = call('get', '/loyalty/notices', HA).get_json()
        check('5.18 all resolved: count 0', n['count'] == 0 and n['unlinked'] == [] and n['gone'] == [], str(n))
        r = call('get', '/loyalty/rewards', HM)
        check('5.18 the manager list carries no address and no key',
              'base_url' not in r.get_data(as_text=True) and BASE not in r.get_data(as_text=True)
              and KEY not in r.get_data(as_text=True))
        call('put', '/loyalty/settings', HA, {'enabled': False})
        db.session.rollback()
        cache1 = loyalty_svc.cached_rewards()
        fake.add_reward(RN, 'Hamburguesa gratis')
        ok = loyalty_svc.refresh_rewards_cache()
        db.session.rollback()
        n = call('get', '/loyalty/notices', HA).get_json()
        check('5.18 loyalty off: the hourly check does nothing and notices are empty, no time',
              ok is False and loyalty_svc.cached_rewards() == cache1
              and n['count'] == 0 and n['checked_at'] is None, str(n))
        fake.remove_reward(RN)
        call('put', '/loyalty/settings', HA, {'enabled': True})

        # ── 5.4 lookup, apply, choose unit, release ─────────────────────────
        t1 = new_ticket()
        line = add(t1, BEER)
        cid = fake.add_canje('540001', RB, 'Ana Ruiz')
        r = call('post', f'/tickets/{t1}/loyalty/lookup', HM, {'pin': '540001'})
        j = r.get_json()
        check('5.4 lookup: customer name, reward, available', r.status_code == 200
              and j['customer_name'] == 'Ana Ruiz' and j['reward_title'] == '1 cerveza gratis'
              and j['available'] is True, str(j))
        check('5.4 lookup does not apply it', fake.state(cid) == 'pendiente')
        def upd(tid):
            return [e for e in emitted if e[0] and e[0][0] == 'ticket:updated'
                    and e[1].get('room') == f'ticket:{tid}' and e[0][1].get('ticket_id') == tid]
        base_upd = len(upd(t1))
        r = call('post', f'/tickets/{t1}/loyalty', HM, {'pin': '540001'})
        j = r.get_json()
        reds = j.get('loyalty_redemptions') or []
        check('5.4 apply: the ticket dict has the redemption, LINKED, discount 6000',
              r.status_code == 200 and len(reds) == 1 and reds[0]['status'] == 'LINKED'
              and reds[0]['discount_cents'] == 6000 and j['discount_cents'] == 6000
              and j['total_cents'] == 0 and j['loyalty_enabled'] is True, str(j)[:300])
        check('5.4 apply: frequenteasy is aplicado', fake.state(cid) == 'aplicado')

        check('5.13 apply emits ticket:updated to the ticket room (no key)',
              len(upd(t1)) == base_upd + 1 and KEY not in json.dumps(upd(t1), default=str), str(upd(t1)))
        check('5.4 no full PIN in the ticket', '540001' not in r.get_data(as_text=True))
        rid = reds[0]['id']
        r = call('post', f'/tickets/{t1}/loyalty', HM, {'pin': '540001'})
        check('5.4 same PIN twice -> 422 YA_APLICADO', r.status_code == 422
              and r.get_json()['error'] == 'YA_APLICADO', r.get_data(as_text=True))
        r = call('patch', f'/tickets/{t1}/loyalty/{rid}', HM, {'line_item_id': line})
        check('5.4 choose unit ok', r.status_code == 200
              and r.get_json()['loyalty_redemptions'][0]['target_line_item_id'] == line)
        check('5.13 choose unit emits ticket:updated', len(upd(t1)) == base_upd + 2, str(len(upd(t1))))
        a = [x for x in audit_rows('LOYALTY_TARGET_CHANGED') if x.entity_id == t1]
        check('5.4 LOYALTY_TARGET_CHANGED audit row', len(a) == 1 and a[0].user_id == mgr.id
              and a[0].after_state['target_line_item_id'] == line, str(len(a)))
        r = call('patch', f'/tickets/{t1}/loyalty/{rid}', HM, {'line_item_id': 'nope'})
        check('5.4 choose a bad unit -> 422 LINEA_INVALIDA', r.status_code == 422
              and r.get_json()['error'] == 'LINEA_INVALIDA')
        r = call('patch', f'/tickets/{t1}/loyalty/{uuid.uuid4()}', HM, {'line_item_id': line})
        check('5.4 unknown redemption -> 404', r.status_code == 404)
        t_other = new_ticket()
        r = call('delete', f'/tickets/{t_other}/loyalty/{rid}', HM)
        check('5.4 redemption of another ticket -> 404', r.status_code == 404)
        r = call('delete', f'/tickets/{t1}/loyalty/{rid}', HM)
        j = r.get_json()
        check('5.4 manual release: RELEASED, discount back', r.status_code == 200
              and j['loyalty_redemptions'][0]['status'] == 'RELEASED' and j['discount_cents'] == 0)
        db.session.rollback()
        ob = LoyaltyOutbox.query.filter_by(redemption_id=rid).all()
        check('5.13 manual release emits ticket:updated', len(upd(t1)) == base_upd + 3, str(len(upd(t1))))
        check('5.4 release queued for the sender', [o.action for o in ob] == ['release'])
        check('5.4 floor update emitted', any(a[0] and a[0][0] == 'floor:update' for a in emitted))
        r = call('delete', f'/tickets/{t1}/loyalty/{rid}', HM)
        check('5.4 release twice -> 422 NO_EDITABLE', r.status_code == 422
              and r.get_json()['error'] == 'NO_EDITABLE')

        # ── 5.15 same PIN again while its 'liberar' is still queued ─────────
        # frequenteasy still says aplicado with this ticket as the reference;
        # the queued liberar would set it pendiente after a new aplicar.
        check('5.15 before the sender runs: frequenteasy still aplicado', fake.state(cid) == 'aplicado')
        r = call('post', f'/tickets/{t1}/loyalty', HM, {'pin': '540001'})
        check('5.15 re-apply while the release is queued -> 422 RECOMPENSA_REGRESANDO',
              r.status_code == 422 and r.get_json()['error'] == 'RECOMPENSA_REGRESANDO'
              and r.get_json()['message'] == 'Se está regresando la recompensa; intenta en un minuto.',
              r.get_data(as_text=True))
        db.session.rollback()
        check('5.15 ... no new row, nothing sent to frequenteasy',
              TicketLoyaltyRedemption.query.filter_by(ticket_id=t1).count() == 1
              and fake.state(cid) == 'aplicado')
        loyalty_svc.process_outbox()
        db.session.rollback()
        check('5.15 the sender gives it back: pendiente, release row done',
              fake.state(cid) == 'pendiente'
              and all(o.done_at is not None for o in LoyaltyOutbox.query.filter_by(redemption_id=rid).all()))
        r = call('post', f'/tickets/{t1}/loyalty', HM, {'pin': '540001'})
        j = r.get_json()
        check('5.15 after the release is done, the same PIN applies again normally',
              r.status_code == 200 and fake.state(cid) == 'aplicado'
              and [x['status'] for x in j['loyalty_redemptions']] == ['RELEASED', 'LINKED']
              and j['discount_cents'] == 6000, r.get_data(as_text=True)[:300])

        # ── 5.16 printed bills name the reward (print agent payload) ────────
        import app.api.tickets as tickets_api  # noqa: E402
        printed = []

        class _Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b''

        def fake_urlopen(req, timeout=None):
            printed.append(json.loads(req.data.decode('utf-8')))
            return _Resp()
        _orig_urlopen = tickets_api.urlopen
        tickets_api.urlopen = fake_urlopen
        try:
            r1 = call('post', f'/tickets/{t1}/print', HM, {})
            r2 = call('post', f'/tickets/{t1}/reprint', HM, {'manager_id': mgr.id})
        finally:
            tickets_api.urlopen = _orig_urlopen
        line = {'name': 'Recompensa: Ana Ruiz · 1 cerveza gratis', 'discount_cents': 6000}

        def has_line(p):
            return any(isinstance(x, dict) and x.get('name') == line['name']
                       and x.get('discount_cents') == line['discount_cents']
                       for x in (p.get('applied_promotions') or []))
        check('5.16 print: the payload carries "Recompensa: <cliente> · <recompensa>" with its discount',
              r1.status_code == 200 and len(printed) >= 1 and has_line(printed[0])
              and sum(1 for x in printed[0]['applied_promotions'] if x['name'].startswith('Recompensa')) == 1,
              str(printed[:1])[:400])
        check('5.16 reprint: the same line', r2.status_code == 200 and len(printed) == 2
              and has_line(printed[1]) and printed[1].get('reprint') is True, str(printed[1:])[:400])
        j = call('get', f'/tickets/{t1}', HM).get_json()
        check('5.16 the ticket screen payload (to_dict) has no reward line in applied_promotions',
              not any(str(x.get('name', '')).startswith('Recompensa')
                      for x in (j.get('applied_promotions') or []))
              and [x['status'] for x in j['loyalty_redemptions']] == ['RELEASED', 'LINKED'], str(j)[:300])

        # ── 5.6 offline needs a failed lookup first ─────────────────────────
        t2 = new_ticket()
        add(t2, BEER)
        fake.fail_mode = '500'
        r = call('post', f'/tickets/{t2}/loyalty', HM, {'pin': '560001', 'reward_id': RB, 'offline': True})
        check('5.6 offline with no failed lookup -> 422 OFFLINE_NO_PERMITIDO', r.status_code == 422
              and r.get_json()['error'] == 'OFFLINE_NO_PERMITIDO', r.get_data(as_text=True))
        r = call('post', f'/tickets/{t2}/loyalty/lookup', HM, {'pin': '560001'})
        j = r.get_json()
        check('5.6 lookup while down -> 422 FRECUENTEASY_NO_RESPONDE with offline_rewards',
              r.status_code == 422 and j['error'] == 'FRECUENTEASY_NO_RESPONDE'
              and [x['reward_id'] for x in j['offline_rewards']] == [RB], str(j))
        t_other2 = new_ticket()
        r = call('post', f'/tickets/{t_other2}/loyalty', HM,
                 {'pin': '560001', 'reward_id': RB, 'offline': True})
        check('5.6 the failed lookup only counts for its own ticket', r.status_code == 422
              and r.get_json()['error'] == 'OFFLINE_NO_PERMITIDO')
        # backdate the attempt: older than 10 minutes does not count
        db.session.execute(text("UPDATE audit_log SET created_at = now() - interval '11 minutes'"
                                " WHERE action = 'LOYALTY_LOOKUP_DOWN'"))
        db.session.commit()
        r = call('post', f'/tickets/{t2}/loyalty', HM, {'pin': '560001', 'reward_id': RB, 'offline': True})
        check('5.6 a failed lookup older than 10 minutes does not count', r.status_code == 422
              and r.get_json()['error'] == 'OFFLINE_NO_PERMITIDO')
        # R2: an online apply that fails with no answer also unlocks offline
        r = call('post', f'/tickets/{t2}/loyalty', HM, {'pin': '560001'})
        j = r.get_json()
        check('5.6 online apply while down -> 422 with offline_rewards', r.status_code == 422
              and j['error'] == 'FRECUENTEASY_NO_RESPONDE' and j.get('offline_rewards'), str(j))
        r = call('post', f'/tickets/{t2}/loyalty', HM, {'pin': '560001', 'reward_id': RB, 'offline': True})
        j = r.get_json()
        check('5.6 offline after a failed attempt -> UNCONFIRMED', r.status_code == 200
              and j['loyalty_redemptions'][0]['status'] == 'UNCONFIRMED'
              and j['loyalty_redemptions'][0]['discount_cents'] == 6000, str(j)[:300])
        fake.fail_mode = None
        db.session.rollback()
        off = TicketLoyaltyRedemption.query.filter_by(ticket_id=t2).one()
        check('5.6 UNCONFIRMED redemption has a queued confirm',
              off.canje_id is None and [o.action for o in
                                        LoyaltyOutbox.query.filter_by(redemption_id=off.id).all()] == ['confirm'])

        # ── 5.7 close carries loyalty_warnings ──────────────────────────────
        t3 = new_ticket()
        l3 = add(t3, BEER)
        add(t3, SNACK)
        c3 = fake.add_canje('570001', RB, 'Beto Lara')
        call('post', f'/tickets/{t3}/loyalty', HM, {'pin': '570001'})
        r = call('post', f'/tickets/{t3}/close', HA, {'payment_type': 'CASH'})
        j = r.get_json()
        check('5.7 close with a used reward: loyalty_warnings is []', r.status_code == 200
              and j.get('loyalty_warnings') == [], r.get_data(as_text=True)[:200])
        t4 = new_ticket()
        l4 = add(t4, BEER)
        add(t4, SNACK)
        fake.add_canje('570002', RB, 'Carla Soto')
        call('post', f'/tickets/{t4}/loyalty', HM, {'pin': '570002'})
        r = call('delete', f'/tickets/{t4}/items/{l4}', HA,
                 {'reason': 'Error de captura', 'pin': MGR_PIN, 'disposition': 'RETURNED'})
        assert r.status_code == 200, r.get_data(as_text=True)
        r = call('post', f'/tickets/{t4}/close', HA, {'payment_type': 'CASH'})
        j = r.get_json()
        check('5.7 close with an unused reward: the warning is in the response',
              r.status_code == 200 and j['loyalty_warnings'] == [
                  'La recompensa de Carla Soto no se usó: se regresó al cliente.'], str(j.get('loyalty_warnings')))

        # ── apply fails after aplicar: the reward is given back, 500 ────────
        t5 = new_ticket()
        add(t5, BEER)
        c5 = fake.add_canje('580001', RB, 'Dani Paz')
        _orig_attach = loyalty_svc._attach
        loyalty_svc._attach = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db broke'))
        r = call('post', f'/tickets/{t5}/loyalty', HM, {'pin': '580001'})
        loyalty_svc._attach = _orig_attach
        check('5.11 a failure after aplicar (storing) -> 500 Spanish, reward back in frequenteasy',
              r.status_code == 500 and 'regresó' in r.get_json()['message']
              and fake.state(c5) == 'pendiente', f'{r.status_code} {fake.state(c5)}')
        # and when the commit itself fails
        real_session_commit = db.session.commit

        calls = {'n': 0}

        def failing_commit():
            calls['n'] += 1
            if calls['n'] == 1:
                raise RuntimeError('commit failed')
            return real_session_commit()
        db.session.commit = failing_commit
        try:
            r = call('post', f'/tickets/{t5}/loyalty', HM, {'pin': '580001'})
        finally:
            db.session.commit = real_session_commit
        check('5.11 a failing commit -> 500, reward released in frequenteasy, no row',
              r.status_code == 500 and fake.state(c5) == 'pendiente'
              and TicketLoyaltyRedemption.query.filter_by(ticket_id=t5).count() == 0,
              f'{r.status_code} {fake.state(c5)}')
        real_rollback = db.session.rollback
        rcalls = {'n': 0}
        ccalls = {'n': 0}

        def failing_commit2():
            ccalls['n'] += 1
            if ccalls['n'] == 1:
                raise RuntimeError('commit failed')
            return real_session_commit()

        def failing_rollback():
            rcalls['n'] += 1
            if rcalls['n'] == 1:
                raise RuntimeError('connection dead')
            return real_rollback()
        db.session.commit, db.session.rollback = failing_commit2, failing_rollback
        try:
            r = call('post', f'/tickets/{t5}/loyalty', HM, {'pin': '580001'})
        finally:
            db.session.commit, db.session.rollback = real_session_commit, real_rollback
        db.session.rollback()
        check('5.11 a raising rollback still sends liberar first (500, reward pendiente)',
              r.status_code == 500 and fake.state(c5) == 'pendiente', f'{r.status_code} {fake.state(c5)}')
        r = call('post', f'/tickets/{t5}/loyalty', HM, {'pin': '580001'})
        check('5.11 and the PIN still works afterwards', r.status_code == 200
              and fake.state(c5) == 'aplicado')

        # ── 5.14 aplicar times out: liberar only if the reward is ours ──────
        Cl = loyalty_client.Client
        orig_apply, orig_release = Cl.apply, Cl.release
        rel = []

        def run_timeout(pin, ref, after=None):
            def apply_then_down(self, canje_id, r_):
                orig_apply(self, canje_id, ref or r_)   # the aplicar DID go through
                if after:
                    after()
                raise loyalty_client.FrequenteasyDown('timeout')
            Cl.apply = apply_then_down
            Cl.release = lambda self, cid: (rel.append(cid), orig_release(self, cid))[1]
            rel.clear()
            tt = new_ticket()
            add(tt, BEER)
            try:
                return tt, call('post', f'/tickets/{tt}/loyalty', HM, {'pin': pin})
            finally:
                Cl.apply, Cl.release = orig_apply, orig_release

        co = fake.add_canje('590001', RB, 'Gus Mora')
        tt, r = run_timeout('590001', 'OTHER-TICKET')
        check('5.14 timeout, reward belongs to another reference: NO liberar sent, still theirs',
              r.status_code == 422 and r.get_json()['error'] == 'FRECUENTEASY_NO_RESPONDE'
              and rel == [] and fake.state(co) == 'aplicado', f'{r.status_code} {rel} {fake.state(co)}')
        cm = fake.add_canje('590002', RB, 'Hugo Sol')
        tt, r = run_timeout('590002', None)
        check('5.14 timeout, frequenteasy shows it aplicado to THIS ticket: released',
              r.status_code == 422 and rel == [cm] and fake.state(cm) == 'pendiente',
              f'{r.status_code} {rel} {fake.state(cm)}')
        cn = fake.add_canje('590003', RB, 'Ida Ríos')

        def lookup_goes_down():
            fake.fail_mode = '500'
        tt, r = run_timeout('590003', None, after=lookup_goes_down)
        fake.fail_mode = None
        check('5.14 timeout and the re-check fails too: no liberar; retry on the same ticket recovers',
              r.status_code == 422 and rel == [] and fake.state(cn) == 'aplicado')
        r = call('post', f'/tickets/{tt}/loyalty', HM, {'pin': '590003'})
        check('5.14 the retry works through the idempotent aplicar', r.status_code == 200
              and r.get_json()['loyalty_redemptions'][0]['status'] == 'LINKED', r.get_data(as_text=True)[:200])

        # ── owner review list ───────────────────────────────────────────────
        t6 = new_ticket()
        rv = TicketLoyaltyRedemption(ticket_id=t6, canje_id=f'{tag}-rv', pin='123456',
                                     customer_name='Eva', reward_id=RB, reward_title='1 cerveza gratis',
                                     kind='PRODUCT', pct=100, status='REVIEW', discount_cents=6000,
                                     review_reason='consumir rechazado', created_by=mgr.id)
        db.session.add(rv)
        db.session.flush()
        db.session.add(LoyaltyOutbox(redemption_id=rv.id, action='consume', attempts=3,
                                     last_error='LLAVE_RECHAZADA'))
        db.session.commit()
        rv_id = rv.id
        r = call('get', '/loyalty/review', HA)
        j = r.get_json()
        it = next((x for x in j['items'] if x['id'] == rv_id), None)
        check('5.12 review list: the case with ticket, hint, who, amount, reason',
              r.status_code == 200 and it is not None and it['ticket_id'] == t6
              and it['pin_hint'] == '••••56' and it['created_by'] == mgr.name
              and it['amount_cents'] == 6000 and it['status'] == 'REVIEW'
              and it['review_reason'] == 'consumir rechazado' and '123456' not in json.dumps(it), str(it))
        check('5.12 review list: pending outbox count and the last error',
              j['pending_outbox'] >= 1 and j['last_error'] == 'LLAVE_RECHAZADA', str(j['last_error']))
        r = call('post', f'/loyalty/review/{rv_id}/resolve', HA, {})
        check('5.12 resolve without a note -> 422', r.status_code == 422)
        r = call('post', f'/loyalty/review/{rv_id}/resolve', HA, {'note': 'Lo arreglé en frequenteasy'})
        check('5.12 resolve ok', r.status_code == 200)
        a = [x for x in audit_rows('LOYALTY_REVIEW_RESOLVED') if x.entity_id == rv_id]
        check('5.12 LOYALTY_REVIEW_RESOLVED audit with the note', len(a) == 1 and a[0].entity_id == rv_id
              and a[0].after_state['note'] == 'Lo arreglé en frequenteasy')
        j = call('get', '/loyalty/review', HA).get_json()
        check('5.12 resolved case leaves the list', rv_id not in [x['id'] for x in j['items']])
        r = call('post', f'/loyalty/review/{rv_id}/resolve', HA, {'note': 'otra vez'})
        check('5.12 resolve twice -> 422 YA_RESUELTO', r.status_code == 422
              and r.get_json()['error'] == 'YA_RESUELTO', r.get_data(as_text=True))
        r = call('post', f'/loyalty/review/{uuid.uuid4()}/resolve', HA, {'note': 'x'})
        check('5.12 resolve a case that is not in review -> 404', r.status_code == 404)
        check('5.12 the redemption row itself is untouched', db.session.get(
            TicketLoyaltyRedemption, rv_id).status == 'REVIEW')

        # ── 5.17 an offline REVIEW case (no canje id) stops blocking its PIN once resolved
        rv2 = TicketLoyaltyRedemption(ticket_id=t6, canje_id=None, pin='565656',
                                      customer_name=None, reward_id=RB, reward_title='1 cerveza gratis',
                                      kind='PRODUCT', pct=100, status='REVIEW', discount_cents=6000,
                                      review_reason='PIN_NO_ENCONTRADO: No existe ese PIN.',
                                      created_by=mgr.id)
        db.session.add(rv2)
        db.session.commit()
        rv2_id = rv2.id
        t7 = new_ticket()
        add(t7, BEER)
        fake.add_canje('565656', RB, 'Cliente Demo')
        j = call('post', f'/tickets/{t7}/loyalty/lookup', HM, {'pin': '565656'}).get_json()
        check('5.17 unresolved REVIEW without canje id blocks its PIN (YA_APLICADO)',
              j.get('available') is False and (j.get('refusal') or {}).get('code') == 'YA_APLICADO', str(j))
        try:
            loyalty_svc.apply_offline(db.session.get(Ticket, t7), '565656', RB, mgr.id)
            off = 'applied'
        except loyalty_svc.LoyaltyRefusal as e:
            off = e.code
        db.session.rollback()
        check('5.17 ... and blocks the offline apply too', off == 'YA_APLICADO', off)
        r = call('post', f'/loyalty/review/{rv2_id}/resolve', HA, {'note': 'PIN revisado con el cliente'})
        check('5.17 owner resolves it', r.status_code == 200, r.get_data(as_text=True))
        j = call('post', f'/tickets/{t7}/loyalty/lookup', HM, {'pin': '565656'}).get_json()
        check('5.17 once resolved, the PIN is available again', j.get('available') is True, str(j))
        try:
            loyalty_svc.apply_offline(db.session.get(Ticket, t7), '565656', RB, mgr.id)
            off = 'applied'
        except loyalty_svc.LoyaltyRefusal as e:
            off = e.code
        db.session.rollback()
        check('5.17 ... and the offline apply is no longer refused', off == 'applied', off)

        # ── 5.5 five wrong PINs per user per 10 minutes ─────────────────────
        clear_attempts()
        t7 = new_ticket()
        codes = []
        for i in range(6):
            r = call('post', f'/tickets/{t7}/loyalty/lookup', HM, {'pin': f'99000{i}'})
            codes.append(r.status_code)
        j = r.get_json()
        check('5.5 five wrong PINs 422, the sixth 429 DEMASIADOS_INTENTOS',
              codes == [422] * 5 + [429] and j['error'] == 'DEMASIADOS_INTENTOS'
              and j['message'] == 'Demasiados PIN incorrectos. Espera unos minutos.', f'{codes} {j}')
        fake.add_canje('550001', RB, 'Fer')
        r = call('post', f'/tickets/{t7}/loyalty', HM, {'pin': '550001'})
        check('5.5 while limited even a right PIN is refused (apply)', r.status_code == 429)
        r = call('post', f'/tickets/{t7}/loyalty/lookup', HA, {'pin': '550001'})
        check('5.5 the limit is per user (admin is not limited)', r.status_code == 200)
        db.session.execute(text("UPDATE audit_log SET created_at = now() - interval '11 minutes'"
                                " WHERE action = 'LOYALTY_PIN_WRONG'"))
        db.session.commit()
        r = call('post', f'/tickets/{t7}/loyalty/lookup', HM, {'pin': '550001'})
        check('5.5 after 10 minutes the user can try again', r.status_code == 200)
        n_wrong = len(audit_rows('LOYALTY_PIN_WRONG'))
        r = call('post', f'/tickets/{t7}/loyalty/lookup', HM, {'pin': '12'})
        check('5.5 a malformed PIN is a 422 PIN_INVALIDO and is not counted as wrong',
              r.status_code == 422 and r.get_json()['error'] == 'PIN_INVALIDO'
              and len(audit_rows('LOYALTY_PIN_WRONG')) == n_wrong)

        # ── 8 reports: the loyalty amount of the day ────────────────────────
        from app.services import email_report_svc
        from app.services.venue_svc import business_day_bounds
        rep_day = datetime(2031, 3, 14).date()
        r_from, r_to = business_day_bounds(rep_day)
        r_at = r_from + timedelta(hours=3)

        def rep_ticket(status, rstatus, discount, pool_saved, closed_at):
            tid = new_ticket()
            db.session.execute(text("UPDATE tickets SET status = :s, closed_at = :c WHERE id = :i"),
                               {'s': status, 'c': closed_at, 'i': tid})
            db.session.add(TicketLoyaltyRedemption(
                ticket_id=tid, canje_id=f'{tag}-rep-{uuid.uuid4().hex[:6]}', pin='777001',
                reward_id=RB, reward_title='Recompensa', kind='PRODUCT', pct=100, status=rstatus,
                discount_cents=discount, pool_saved_cents=pool_saved, created_by=mgr.id))
            db.session.commit()
            return tid

        base = email_report_svc._summary(r_from, r_to - timedelta(microseconds=1)).get('loyalty_cents')
        check('8.0 summary has loyalty_cents, 0 on a day without rewards', base == 0, str(base))
        rep_ticket('CLOSED', 'CONSUMED', 6000, 0, r_at)
        rep_ticket('CLOSED', 'CONSUMED', 0, 2500, r_at)
        rep_ticket('CLOSED', 'REVIEW', 1000, 0, r_at)
        rep_ticket('CLOSED', 'RELEASED', 9000, 0, r_at)
        rep_ticket('OPEN', 'CONSUMED', 4000, 0, None)
        rep_ticket('VOID', 'REVIEW', 3000, 0, r_at)
        rep_ticket('CLOSED', 'CONSUMED', 7000, 0, r_to + timedelta(hours=1))
        s = email_report_svc._summary(r_from, r_to - timedelta(microseconds=1))
        check('8.1 summary loyalty = consumed discount + pool saved + review on closed tickets (9500)',
              s['loyalty_cents'] == 9500, str(s['loyalty_cents']))
        html = email_report_svc._build_html('2031-03-14', s, [], [], [], [])
        check('8.1 the email shows the row "Recompensas de lealtad" with $95.00',
              'Recompensas de lealtad' in html and '$95.00' in html
              and html.index('Descuentos y Promociones') < html.index('Recompensas de lealtad'))
        s0 = email_report_svc._summary(r_to + timedelta(days=30), r_to + timedelta(days=31))
        html0 = email_report_svc._build_html('x', s0, [], [], [], [])
        check('8.1 a day without rewards shows no loyalty row', 'Recompensas de lealtad' not in html0)
        check('8.4 the summary carries the reward notices', s.get('loyalty_notices', {}).get('count') == 0,
              str(s.get('loyalty_notices')))
        notes = {'count': 3, 'checked_at': None,
                 'unlinked': [{'reward_id': 'a', 'title': 'Hamburguesa <b>gratis</b>'}],
                 'renamed': [{'reward_id': 'b', 'old': '1 cerveza gratis', 'new': '1 hamburguesa gratis'}],
                 'gone': [{'reward_id': 'c', 'title': 'Ya no existe'}]}
        html_n = email_report_svc._build_html('x', dict(s0, loyalty_notices=notes), [], [], [], [])
        check('8.4 the email lists new, renamed and gone rewards, names escaped',
              'sin ligar' in html_n and 'Hamburguesa &lt;b&gt;gratis&lt;/b&gt;' in html_n
              and '<b>gratis</b>' not in html_n and '1 cerveza gratis' in html_n
              and '1 hamburguesa gratis' in html_n and 'Ya no existe' in html_n
              and 'Configuración → Lealtad' in html_n)
        check('8.4 no notices: no frequenteasy box', 'sin ligar' not in html0)
        qs = f'?from={rep_day.isoformat()}&to={rep_day.isoformat()}'
        r = call('get', f'/reports/promotions{qs}', HA)
        row = next((x for x in r.get_json() if x['promotion_name'] == 'Recompensas de lealtad'), None)
        check('8.2 promotions report lists the loyalty rewards (9500, 3 tickets)',
              r.status_code == 200 and row is not None and row['discount_cents'] == 9500
              and row['tickets_count'] == 3 and row['promo_type'] == 'LOYALTY', str(row))
        r = call('get', '/reports/promotions?from=2031-03-20&to=2031-03-20', HA)
        check('8.2 a day without rewards has no loyalty entry',
              all(x['promotion_name'] != 'Recompensas de lealtad' for x in r.get_json()))
        check('8.3 RELEASED, open, void and other-day redemptions are excluded (9500, not 9500+9000+...)',
              s['loyalty_cents'] == 9500 and row['discount_cents'] == 9500)

        # ── the key is nowhere ──────────────────────────────────────────────
        leaked = [b[:80] for b in bodies if KEY in b]
        check(f'5.1 the API key is in none of the {len(bodies)} response bodies', not leaked, str(leaked))
        db.session.rollback()
        all_audit = json.dumps([[a.before_state, a.after_state, a.reason] for a in AuditLog.query.all()],
                               default=str)
        check('5.1 the API key is in no audit row', KEY not in all_audit)
        check('5.1 the API key is in no socket event', KEY not in json.dumps(emitted, default=str))
    finally:
        socketio.emit = _orig_emit
        fake.fail_mode = None
        db.session.rollback()
        db.session.execute(text(
            "DELETE FROM loyalty_outbox WHERE redemption_id IN (SELECT id FROM ticket_loyalty_redemptions"
            " WHERE ticket_id = ANY(:t))"), {'t': ticket_ids})
        db.session.execute(text("DELETE FROM ticket_loyalty_redemptions WHERE ticket_id = ANY(:t)"),
                           {'t': ticket_ids})
        db.session.execute(text("DELETE FROM loyalty_reward_links WHERE reward_id LIKE :p"), {'p': f'{tag}-%'})
        db.session.execute(text("DELETE FROM settings WHERE key LIKE 'loyalty.%'"))
        db.session.execute(text("DELETE FROM audit_log WHERE action IN"
                                " ('LOYALTY_PIN_WRONG','LOYALTY_LOOKUP_DOWN')"))
        db.session.execute(text("UPDATE tickets SET status = 'VOID' WHERE id = ANY(:t) AND status = 'OPEN'"),
                           {'t': ticket_ids})
        db.session.execute(text("UPDATE menu_items SET is_active = false WHERE id = ANY(:m)"), {'m': menu_ids})
        db.session.commit()
        server.shutdown()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
