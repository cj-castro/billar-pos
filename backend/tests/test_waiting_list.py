"""The waiting list ("Lista de espera"), end to end through the API.

The list was dropped at Bola 8 after April 2026 because of bugs (groups and
tabs went missing, reordering snapped back, one group could get two tabs).
This pins every list action, and the floor-map path fixed on 2026-12-08:
opening a table from the floor map for a group that already has a tab moves
that tab instead of opening a second one.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Passes on a fresh one (init-db + seed.py + migrations).
Run:  python -m tests.test_waiting_list
"""
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db, socketio  # noqa: E402
from app.models.menu import MenuItem  # noqa: E402
from app.models.resource import PoolTableConfig, Resource  # noqa: E402
from app.models.user import User  # noqa: E402

passed = failed = 0


def check(label, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}" + (f"  -- {detail}" if detail else ''))
    else:
        failed += 1
        print(f"FAIL  {label}" + (f"  -- {detail}" if detail else ''))


def scalar(sql, **kw):
    db.session.expire_all()
    return db.session.execute(text(sql), kw).scalar()


app = create_app()
app.config['TESTING'] = True
client = app.test_client()


def token(user, role):
    return {'Authorization': 'Bearer ' + create_access_token(
        identity=user.id, additional_claims={'role': role, 'name': user.name})}


with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    wtr = User.query.filter_by(role='WAITER', is_active=True).first()
    MGR, WTR = token(adm, 'ADMIN'), token(wtr, 'WAITER')
    if not scalar("SELECT 1 FROM cash_sessions WHERE status = 'OPEN'"):
        db.session.execute(text("""INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at)
                                   VALUES (gen_random_uuid()::text, CURRENT_DATE, 'OPEN', 0, :u, now())"""), {'u': adm.id})

    tag = uuid.uuid4().hex[:4].upper()
    res = {}
    for code, kind in (('P1', 'POOL_TABLE'), ('P2', 'POOL_TABLE'), ('P3', 'POOL_TABLE'), ('P4', 'POOL_TABLE'),
                       ('F1', 'REGULAR_TABLE'), ('F2', 'REGULAR_TABLE'), ('F3', 'REGULAR_TABLE'),
                       ('F4', 'REGULAR_TABLE'), ('F5', 'REGULAR_TABLE'), ('F6', 'REGULAR_TABLE'),
                       ('F7', 'REGULAR_TABLE'), ('F8', 'REGULAR_TABLE'), ('F9', 'REGULAR_TABLE'),
                       ('F10', 'REGULAR_TABLE'), ('F11', 'REGULAR_TABLE'), ('F12', 'REGULAR_TABLE'),
                       ('F13', 'REGULAR_TABLE'), ('F14', 'REGULAR_TABLE'), ('F15', 'REGULAR_TABLE'),
                       ('F16', 'REGULAR_TABLE'), ('F17', 'REGULAR_TABLE'), ('F18', 'REGULAR_TABLE'),
                       ('P5', 'POOL_TABLE'), ('P6', 'POOL_TABLE')):
        r = Resource(code=f'W{code}{tag}', name=f'Prueba lista {code}', type=kind, status='AVAILABLE')
        db.session.add(r)
        db.session.flush()
        if kind == 'POOL_TABLE':
            db.session.add(PoolTableConfig(resource_id=r.id, billing_mode='PER_MINUTE', rate_cents=100,
                                           promo_free_minutes=0))
        res[code] = r.id
    db.session.commit()

    def n(name):
        return f'{name} {tag}'

    def post(path, body, h=WTR):
        r = client.post(path, json=body, headers=h)
        return r.status_code, r.get_json()

    def patch(path, body, h=WTR):
        r = client.patch(path, json=body, headers=h)
        return r.status_code, r.get_json()

    def add(name, **kw):
        return post('/api/v1/waiting-list', {'party_name': n(name), 'party_size': 2, **kw})

    def active():
        """This run's groups in list order as (name, rank among them, status)."""
        rows = client.get('/api/v1/waiting-list', headers=WTR).get_json()
        mine = [e for e in rows if e['party_name'].endswith(tag)]
        return [(e['party_name'].rsplit(' ', 1)[0], i, e['status']) for i, e in enumerate(mine, start=1)]

    def contiguous():
        """Every active entry (any run) is numbered 1..N with no gaps or repeats."""
        pos = [e['position'] for e in client.get('/api/v1/waiting-list', headers=WTR).get_json()]
        return pos == list(range(1, len(pos) + 1)), pos

    def names():
        return [a[0] for a in active()]

    def open_tabs(name):
        db.session.expire_all()
        return db.session.execute(text("""SELECT t.id, t.resource_id FROM tickets t
                                          WHERE t.customer_name = :c AND t.status = 'OPEN'"""),
                                  {'c': n(name)}).all()

    def rstatus(code):
        return scalar("SELECT status FROM resources WHERE id = :i", i=res[code])

    def running_timers(ticket_id):
        return scalar("SELECT count(*) FROM pool_timer_sessions WHERE ticket_id = :t AND end_time IS NULL", t=ticket_id)

    def entry(eid):
        return scalar("SELECT status || '|' || coalesce(floor_resource_id, '') FROM waiting_list WHERE id = :i", i=eid)

    def add_product(ticket_id):
        for it in MenuItem.query.filter_by(is_active=True).all():
            s, _ = post(f'/api/v1/tickets/{ticket_id}/items', {'menu_item_id': it.id, 'quantity': 1})
            if s in (200, 201):
                return it.name
        return None

    def lines(ticket_id):
        return scalar("SELECT count(*) FROM ticket_line_items WHERE ticket_id = :t AND status <> 'VOIDED'", t=ticket_id)

    # 1. order and manual reorder
    ids = {k: add(k)[1]['id'] for k in ('Ana', 'Beto', 'Carla')}
    check('1. three groups in arrival order 1,2,3',
          active() == [('Ana', 1, 'WAITING'), ('Beto', 2, 'WAITING'), ('Carla', 3, 'WAITING')], active())
    s, _ = patch(f"/api/v1/waiting-list/{ids['Carla']}/move", {'direction': 'up'})
    check('1b. a waiter cannot reorder', s == 403, s)
    patch(f"/api/v1/waiting-list/{ids['Carla']}/move", {'direction': 'up'}, MGR)
    patch(f"/api/v1/waiting-list/{ids['Carla']}/move", {'direction': 'up'}, MGR)
    check('1c. manager moves Carla to the top', names() == ['Carla', 'Ana', 'Beto'], active())
    patch(f"/api/v1/waiting-list/{ids['Ana']}/status", {'status': 'CANCELLED'})
    check('1d. cancelling keeps the manual order, renumbered with no gaps',
          [(a, b) for a, b, _ in active()] == [('Carla', 1), ('Beto', 2)] and contiguous()[0], (active(), contiguous()))
    s, _ = patch(f"/api/v1/waiting-list/{ids['Beto']}/move", {'direction': 'sideways'}, MGR)
    check('1e. a bad direction is refused', s == 400, s)

    s, d = add('Sin ticket', floor_resource_id=res['F1'])
    check('2. a table without a ticket is refused (TICKET_REQUIRED)', s == 422 and d.get('error') == 'TICKET_REQUIRED', (s, d))

    # 3. seat at a regular table, then to pool from the list
    s, _ = post(f"/api/v1/waiting-list/{ids['Beto']}/assign", {'resource_id': res['F1']})
    tabs = open_tabs('Beto')
    check('3. seated at a regular table: SEATED, one tab, table in use',
          s == 201 and ('Beto', 2, 'SEATED') in active() and len(tabs) == 1 and rstatus('F1') == 'IN_USE', (s, active(), tabs))
    beto = tabs[0][0]
    s, _ = post(f"/api/v1/waiting-list/{ids['Beto']}/assign", {'resource_id': res['P1']})
    tabs = open_tabs('Beto')
    check('3b. to pool from the list: the same tab moves, old table free, one running timer, leaves the list',
          s == 201 and len(tabs) == 1 and tabs[0] == (beto, res['P1']) and rstatus('F1') == 'AVAILABLE'
          and running_timers(beto) == 1 and 'Beto' not in names(), (s, tabs, rstatus('F1'), running_timers(beto)))

    s, _ = post(f"/api/v1/waiting-list/{ids['Carla']}/assign", {'resource_id': res['P1']})
    check('4. a busy pool table is refused; still waiting, no tab',
          s == 409 and ('Carla', 1, 'WAITING') in active() and not open_tabs('Carla'), (s, active()))

    # 5. no-show
    s, e = add('Eva')
    post(f"/api/v1/waiting-list/{e['id']}/assign", {'resource_id': res['F2']})
    s, _ = patch(f"/api/v1/waiting-list/{e['id']}/status", {'status': 'NO_SHOW'})
    check('5. no-show with an empty tab cancels the tab and frees the table',
          s == 200 and not open_tabs('Eva') and rstatus('F2') == 'AVAILABLE', (s, open_tabs('Eva'), rstatus('F2')))
    s, f = add('Fer')
    post(f"/api/v1/waiting-list/{f['id']}/assign", {'resource_id': res['F2']})
    fer = open_tabs('Fer')[0][0]
    product = add_product(fer)
    if product:
        s, d = patch(f"/api/v1/waiting-list/{f['id']}/status", {'status': 'NO_SHOW'})
        check('5b. no-show refused when the tab has products; tab kept',
              s == 422 and len(open_tabs('Fer')) == 1 and 'Fer' in names(), (s, d))
    else:
        print('NOTE  5b. skipped: no product could be added on this database')

    s, _ = post(f"/api/v1/waiting-list/{f['id']}/dequeue", {})
    check('6. leave the list but keep the table: out of the list, tab open',
          s == 200 and 'Fer' not in names() and len(open_tabs('Fer')) == 1, (s, active()))

    s, d = post('/api/v1/tickets', {'resource_id': res['F3'], 'customer_name': n('Gil')})
    gil_tab = d['id']
    s1, g = add('Gil', floor_ticket_id=gil_tab)
    s2, d2 = add('Gil 2', floor_ticket_id=gil_tab)
    check('7. a tab joins the list as SEATED; the same tab twice is refused',
          s1 == 201 and g['status'] == 'SEATED' and s2 == 409 and d2.get('error') == 'TICKET_ALREADY_QUEUED', (s1, s2, d2))

    # 8. closed bar
    s, h = add('Hugo')
    session_id = scalar("SELECT id FROM cash_sessions WHERE status = 'OPEN' LIMIT 1")
    db.session.execute(text("UPDATE cash_sessions SET status = 'CLOSED' WHERE id = :i"), {'i': session_id})
    db.session.commit()
    s, d = post(f"/api/v1/waiting-list/{h['id']}/assign", {'resource_id': res['P2']})
    db.session.execute(text("UPDATE cash_sessions SET status = 'OPEN' WHERE id = :i"), {'i': session_id})
    db.session.commit()
    check('8. closed bar: seating refused, nothing changes',
          s == 403 and d.get('error') == 'BAR_CLOSED' and ('Hugo', 'WAITING') in [(a, c) for a, _, c in active()]
          and not open_tabs('Hugo') and rstatus('P2') == 'AVAILABLE', (s, d))

    # 9. FLOOR MAP: open a pool table for a group that already has a tab (with a product on it)
    if product:
        add_product(gil_tab)
    lines_before = lines(gil_tab)
    s, d = post('/api/v1/tickets', {'resource_id': res['P2'], 'customer_name': n('Gil'), 'waiting_list_entry_id': g['id']})
    tabs = open_tabs('Gil')
    check('9. floor map -> pool table for a group with a tab: the SAME tab is returned, no second tab',
          s in (200, 201) and d.get('id') == gil_tab and len(tabs) == 1, (s, d.get('id') if isinstance(d, dict) else d, tabs))
    check('9b. ...the tab is on the pool table with its products and one running timer',
          len(tabs) == 1 and tabs[0][1] == res['P2'] and lines(gil_tab) == lines_before and running_timers(gil_tab) == 1,
          (tabs, lines(gil_tab), lines_before, running_timers(gil_tab)))
    check('9c. ...the regular table it left is free and the group left the list',
          rstatus('F3') == 'AVAILABLE' and rstatus('P2') == 'IN_USE' and entry(g['id']).startswith('ASSIGNED'),
          (rstatus('F3'), entry(g['id'])))

    # 10. FLOOR MAP: regular table for a seated group -> stays in the list at the new table
    s, d = post('/api/v1/tickets', {'resource_id': res['F4'], 'customer_name': n('Iris')})
    iris_tab = d['id']
    s, i = add('Iris', floor_ticket_id=iris_tab)
    s, d = post('/api/v1/tickets', {'resource_id': res['F5'], 'customer_name': n('Iris'), 'waiting_list_entry_id': i['id']})
    tabs = open_tabs('Iris')
    check('10. floor map -> regular table for a seated group: same tab, moved, no timer',
          s in (200, 201) and d.get('id') == iris_tab and tabs == [(iris_tab, res['F5'])] and running_timers(iris_tab) == 0,
          (s, tabs))
    check('10b. ...the group stays in the list, SEATED at the new table; old table free',
          entry(i['id']) == f"SEATED|{res['F5']}" and rstatus('F4') == 'AVAILABLE' and 'Iris' in names(),
          (entry(i['id']), rstatus('F4')))

    # 11. FLOOR MAP: the table the group is already on -> occupied, nothing changes
    s, d = post('/api/v1/tickets', {'resource_id': res['F5'], 'customer_name': n('Iris'), 'waiting_list_entry_id': i['id']})
    check('11. floor map -> the table the group is on: refused, nothing changes',
          s == 409 and open_tabs('Iris') == [(iris_tab, res['F5'])] and entry(i['id']) == f"SEATED|{res['F5']}", (s, d))

    # 12. stale entry: SEATED but its tab was closed meanwhile -> a new tab, no crash
    s, d = post('/api/v1/tickets', {'resource_id': res['F6'], 'customer_name': n('Juan')})
    juan_tab = d['id']
    s, j = add('Juan', floor_ticket_id=juan_tab)
    db.session.execute(text("UPDATE tickets SET status = 'CLOSED', closed_at = now() WHERE id = :t"), {'t': juan_tab})
    db.session.execute(text("UPDATE resources SET status = 'AVAILABLE' WHERE id = :r"), {'r': res['F6']})
    db.session.commit()
    s, d = post('/api/v1/tickets', {'resource_id': res['P3'], 'customer_name': n('Juan'), 'waiting_list_entry_id': j['id']})
    check('12. seated group whose tab was closed: a new tab opens, group leaves the list',
          s == 201 and d.get('id') != juan_tab and len(open_tabs('Juan')) == 1 and entry(j['id']).startswith('ASSIGNED'),
          (s, entry(j['id'])))

    # 13. a waiting group (no tab) from the floor map: unchanged behaviour
    s, k = add('Karla')
    s, d = post('/api/v1/tickets', {'resource_id': res['P4'], 'customer_name': n('Karla'), 'waiting_list_entry_id': k['id']})
    check('13. waiting group without a tab from the floor map: new tab, leaves the list',
          s == 201 and len(open_tabs('Karla')) == 1 and entry(k['id']).startswith('ASSIGNED'), (s, entry(k['id'])))

    # 13b. a waiting group taken from the floor map from the MIDDLE of the line: no gap left behind
    s, l1 = add('Lalo')
    s, l2 = add('Memo')
    s, d = post('/api/v1/tickets', {'resource_id': res['F7'], 'customer_name': n('Lalo'), 'waiting_list_entry_id': l1['id']})
    check('13b. floor map takes a group from the middle of the line: the rest renumbered 1..N',
          s == 201 and 'Lalo' not in names() and 'Memo' in names() and contiguous()[0], (s, contiguous()[1]))

    # 15. the floor map tells the other screens the list changed, with the event the web app listens to
    screen = socketio.test_client(app, flask_test_client=client)
    screen.emit('join', {'room': 'floor'})
    screen.get_received()
    s, o = add('Olga')
    screen.get_received()
    s, d = post('/api/v1/tickets', {'resource_id': res['F8'], 'customer_name': n('Olga'), 'waiting_list_entry_id': o['id']})
    events = [m['name'] for m in screen.get_received()]
    check('15. floor map takes a waiting group: other screens get "waiting:update"',
          s == 201 and 'waiting:update' in events, (s, events))
    screen.disconnect()

    # 16. a stale pick: the group was already seated elsewhere (e.g. from another tablet) -> refused, no extra tab
    tabs_before = len(open_tabs('Olga'))
    s, d = post('/api/v1/tickets', {'resource_id': res['F9'], 'customer_name': n('Olga'), 'waiting_list_entry_id': o['id']})
    check('16. picking a group that already left the list is refused; no second tab, table stays free',
          s == 409 and isinstance(d, dict) and d.get('error') == 'WAITLIST_ENTRY_NOT_ACTIVE'
          and len(open_tabs('Olga')) == tabs_before and rstatus('F9') == 'AVAILABLE', (s, d, rstatus('F9')))

    # ── Ticket side: the manager's order survives a tab ending or moving ──
    def order(subset):
        return [x for x in names() if x in subset]

    def tab_of(name):
        return open_tabs(name)[0][0]

    def up(eid, times):
        for _ in range(times):
            patch(f"/api/v1/waiting-list/{eid}/move", {'direction': 'up'}, MGR)

    def pay(ticket_id):
        s, d = post(f'/api/v1/tickets/{ticket_id}/close', {'payment_type': 'CASH'}, MGR)
        if s != 200:
            total = client.get(f'/api/v1/tickets/{ticket_id}', headers=MGR).get_json().get('total_cents', 0)
            s, d = post(f'/api/v1/tickets/{ticket_id}/close', {'payment_type': 'CASH', 'tendered_cents': total}, MGR)
        return s, d

    grp = {}
    for k, table in (('Qa', 'F10'), ('Qb', 'F11'), ('Qc', 'F12'), ('Qd', 'F13')):
        s, e = add(k)
        post(f"/api/v1/waiting-list/{e['id']}/assign", {'resource_id': res[table]})
        grp[k] = e['id']
    up(grp['Qd'], 3); up(grp['Qc'], 2); up(grp['Qb'], 1)
    Q = {'Qa', 'Qb', 'Qc', 'Qd', 'Qe'}
    check('17. manager order set to Qd, Qc, Qb, Qa (reverse of arrival)', order(Q) == ['Qd', 'Qc', 'Qb', 'Qa'], order(Q))
    s, d = post(f"/api/v1/tickets/{tab_of('Qa')}/cancel", {}, MGR)
    check("17b. Qa's empty tab cancelled: the rest keep the manager's order, numbered 1..N",
          s == 200 and order(Q) == ['Qd', 'Qc', 'Qb'] and contiguous()[0], (s, d, order(Q), contiguous()[1]))
    s, d = pay(tab_of('Qb'))
    check("17c. Qb's tab paid: the rest keep the manager's order, numbered 1..N",
          s == 200 and order(Q) == ['Qd', 'Qc'] and contiguous()[0], (s, d, order(Q)))
    s, e = add('Qe')
    post(f"/api/v1/waiting-list/{e['id']}/assign", {'resource_id': res['F10']})
    up(e['id'], 2)
    s, d = post(f"/api/v1/tickets/{tab_of('Qd')}/force-close", {'reason': 'prueba lista'}, MGR)
    check("17d. Qd's tab force-closed: the rest keep the manager's order (Qe before Qc)",
          s == 200 and order(Q) == ['Qe', 'Qc'] and contiguous()[0], (s, d, order(Q)))

    # 18. ticket-screen "Transferir" for seated groups
    s, g1 = add('Ra'); post(f"/api/v1/waiting-list/{g1['id']}/assign", {'resource_id': res['F14']})
    s, g2 = add('Rb'); post(f"/api/v1/waiting-list/{g2['id']}/assign", {'resource_id': res['F15']})
    s, g3 = add('Rc')
    R = {'Ra', 'Rb', 'Rc'}
    s, d = post(f"/api/v1/tickets/{tab_of('Ra')}/transfer", {'target_resource_id': res['P5']})
    check('18. ticket screen moves a seated group to pool: it leaves the list, no gap',
          s == 200 and order(R) == ['Rb', 'Rc'] and contiguous()[0], (s, order(R), contiguous()[1]))
    rank_before = names().index('Rb')
    s, d = post(f"/api/v1/tickets/{tab_of('Rb')}/transfer", {'target_resource_id': res['F16']})
    check('18b. ticket screen moves a seated group to another regular table: same place, new table',
          s == 200 and names().index('Rb') == rank_before and entry(g2['id']) == f"SEATED|{res['F16']}", (s, entry(g2['id'])))

    # 19. a group that already got its pool table stays out when its tab moves to a regular table
    rb_tab = tab_of('Rb')
    post(f'/api/v1/tickets/{rb_tab}/transfer', {'target_resource_id': res['P6']})
    s, d = post(f'/api/v1/tickets/{rb_tab}/transfer', {'target_resource_id': res['F17']})
    check('19. after playing, moving the tab to a regular table does NOT put the group back in the list',
          s == 200 and 'Rb' not in names() and entry(g2['id']).startswith('ASSIGNED') and contiguous()[0], (s, entry(g2['id'])))
    s, back = post('/api/v1/waiting-list', {'party_name': n('Rb'), 'party_size': 2, 'floor_ticket_id': rb_tab})
    check('19b. a waiter can put the group back: it joins at the END of the line, seated',
          s == 201 and back['status'] == 'SEATED' and names()[-1] == 'Rb' and contiguous()[0], (s, back.get('status'), names()[-3:]))
    s, d = pay(rb_tab)
    check('19c. paying that tab takes the NEW entry off the list; the old one stays as it was',
          s == 200 and 'Rb' not in names() and entry(back['id']).startswith('ASSIGNED') and entry(g2['id']).startswith('ASSIGNED'),
          (s, entry(back['id']), entry(g2['id'])))

    # 20. a tab whose group is not in the list: closing it leaves the list alone
    snap = [(e['id'], e['position']) for e in client.get('/api/v1/waiting-list', headers=WTR).get_json()]
    s, d = post('/api/v1/tickets', {'resource_id': res['F18'], 'customer_name': n('Solo')})
    s, d = pay(d['id'])
    check('20. paying a tab that is not on the list leaves the list unchanged',
          s == 200 and [(e['id'], e['position']) for e in client.get('/api/v1/waiting-list', headers=WTR).get_json()] == snap, s)

    h = client.get('/api/v1/waiting-list/history', headers=WTR).get_json()
    check('14b. positions stay 1..N with no gaps after all of the above', contiguous()[0], contiguous()[1])
    check('14. history lists finished groups with their status',
          {'ASSIGNED', 'CANCELLED', 'NO_SHOW'} <= {e['status'] for e in h if e['party_name'].endswith(tag)})

print(f'\n{passed} passed, {failed} failed')
sys.exit(1 if failed else 0)
