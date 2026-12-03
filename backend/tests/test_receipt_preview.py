"""Receipt preview / print mode -- against a SCRATCH database.

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Section 1: the printing.mode setting and the screen-mode print paths.
Section 2: the receipt layout port equals the real print agent line by line,
and GET /tickets/<id>/receipt-preview.

    python -m tests.test_receipt_preview
"""
import importlib.util
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

url = os.environ.get('DATABASE_URL', '')
if 'scratch' not in url.rsplit('/', 1)[-1]:
    sys.exit(f'REFUSING: DATABASE_URL must point at a *scratch* database, got {url!r}')

from flask import g  # noqa: E402
from flask_jwt_extended import create_access_token  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import create_app  # noqa: E402
from app.api import tickets as tickets_mod  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.audit import AuditLog  # noqa: E402
from app.models.menu import MenuCategory, MenuItem  # noqa: E402
from app.models.print_job import PrintJob  # noqa: E402
from app.models.setting import Setting  # noqa: E402
from app.models.ticket import Ticket, TicketLineItem  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import receipt_layout_svc, settings_svc  # noqa: E402

os.environ['DISABLE_LOGO'] = '1'  # the agent must not add a raster logo


def _load_print_agent():
    """Import the standalone Windows print agent by path (not a package)."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        '..', 'scripts', 'print_agent', 'print_agent.py')
    spec = importlib.util.spec_from_file_location('print_agent_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def escpos_lines(raw, changes=None):
    """Read ESC/POS bytes the way the preview models them: styled text lines.
    Walks byte by byte (a parameter byte may be 0x0A, so never split on LF).
    One style per line is the model; a style change after a line's first
    character is appended to `changes` as (line index, kind) so a test can see it."""
    lines, buf = [], bytearray()
    align, bold, double = 'left', False, False
    first = None  # style when the first character of the current line was written
    i, n = 0, len(raw)
    while i < n:
        b = raw[i]
        if b == 0x1B:
            c = raw[i + 1]
            if c == 0x40:
                i += 2
            elif c == 0x74:
                i += 3
            elif c == 0x61:
                align = {0: 'left', 1: 'center', 2: 'right'}[raw[i + 2]]
                if buf and changes is not None:
                    changes.append((len(lines), 'align'))
                i += 3
            elif c == 0x45:
                bold = raw[i + 2] != 0
                if buf and changes is not None:
                    changes.append((len(lines), 'bold'))
                i += 3
            elif c == 0x21:
                double = bool(raw[i + 2] & 0x30)
                if buf and changes is not None:
                    changes.append((len(lines), 'double'))
                i += 3
            elif c == 0x64:
                for _ in range(raw[i + 2]):
                    lines.append({'text': '', 'bold': bold, 'double': double, 'align': align})
                i += 3
            else:
                raise ValueError(f'unknown ESC command {c:#x} at {i}')
        elif b == 0x1D:
            c = raw[i + 1]
            if c == 0x56:
                i += 4 if raw[i + 2] in (0x41, 0x42) else 3
            elif c == 0x76:
                raise ValueError('raster logo found: DISABLE_LOGO did not work')
            else:
                raise ValueError(f'unknown GS command {c:#x} at {i}')
        elif b == 0x0A:
            st = first or {'bold': bold, 'double': double, 'align': align}
            lines.append({'text': bytes(buf).decode('cp850'), **st})
            buf, first = bytearray(), None
            i += 1
        else:
            if first is None:
                first = {'bold': bold, 'double': double, 'align': align}
            buf.append(b)
            i += 1
    if buf:
        raise ValueError('receipt ends without a line feed')
    return lines


def diff_detail(want, got):
    """Compact line-by-line diff of two styled-line lists."""
    out = []
    for k in range(max(len(want), len(got))):
        w = want[k] if k < len(want) else None
        g = got[k] if k < len(got) else None
        if w != g:
            out.append(f'#{k} agent={w} port={g}')
    return ' | '.join(out[:6]) + (f' (+{len(out) - 6} more)' if len(out) > 6 else '')


def _item(name, qty=1, price=10000, mods=None, notes='', promos=None, status='SENT'):
    return {'menu_item_name': name, 'quantity': qty, 'unit_price_cents': price,
            'modifiers': mods or [], 'notes': notes, 'promotions': promos or [], 'status': status}


_BASE = {'id': 'a1b2c3d4-0000-4000-8000-00000000ab12', 'resource_code': 'M3',
         'opened_at': '2026-12-03T20:15:00Z', 'closed_at': '2026-12-03T22:40:00Z'}

FIXTURES = {
    'cash': (dict(_BASE, line_items=[_item('Cerveza Corona', 2, 4500), _item('Nachos', 1, 9000)],
                  subtotal_cents=18000, payment_type='CASH', tendered_cents=20000, change_due=2000), False, False),
    'card with tip': (dict(_BASE, line_items=[_item('Hamburguesa', 1, 15000)], subtotal_cents=15000,
                           tip_cents=2250, payment_type='CARD'), False, False),
    'split payment_type_2': (dict(_BASE, line_items=[_item('Torre Cerveza', 1, 30000)], subtotal_cents=30000,
                                  payment_type='CASH', payment_type_2='CARD',
                                  tendered_cents=10000, tendered_cents_2=20000), False, False),
    'manual discount pct': (dict(_BASE, line_items=[_item('Alitas', 1, 20000)], subtotal_cents=20000,
                                 discount_cents=2000, manual_discount_pct=10, payment_type='CASH',
                                 tendered_cents=18000), False, False),
    'promotion line': (dict(_BASE, line_items=[_item('Cerveza', 2, 5000, promos=[
                                {'name': '2x1 Cerveza', 'discount_cents': 5000}])],
                            subtotal_cents=10000, discount_cents=5000,
                            applied_promotions=[{'name': '2x1 Cerveza', 'discount_cents': 5000},
                                                {'name': 'Recompensa de lealtad', 'discount_cents': 0}],
                            payment_type='CARD'), False, False),
    'pool time': (dict(_BASE, line_items=[_item('Agua', 1, 2500)], subtotal_cents=2500, pool_time_cents=12000,
                       timer_sessions=[
                           {'charge_cents': 12000, 'duration_seconds': 5400, 'billing_mode': 'PER_HOUR',
                            'resource_code': 'P2', 'start_time': '2026-12-03T20:00:00Z',
                            'end_time': '2026-12-03T21:30:00Z'},
                           {'charge_cents': 0, 'duration_seconds': 600, 'billing_mode': 'PER_HOUR',
                            'resource_code': 'P3', 'start_time': '2026-12-03T22:30:00Z', 'end_time': None}],
                       payment_type='EXTERNAL'), False, False),
    'long name with modifier': (dict(_BASE, line_items=[
        _item('Hamburguesa Especial de la Casa con Queso Extra Grande', 2, 18000,
              mods=[{'name': 'Sin cebolla', 'price_cents': 0}, {'name': 'Tocino extra', 'price_cents': 2000},
                    {'name': 'Aguacate y queso manchego', 'price_cents': 3000}],
              notes='bien cocida'),
        _item('Hamburguesa Especial de la Casa con Queso Extra Grande', 1, 18000)],
        subtotal_cents=60000, payment_type='CASH', tendered_cents=60000), False, False),
    'Jalapeno': (dict(_BASE, line_items=[_item('Jalapeño Poppers', 1, 8000, mods=[{'name': 'Piña', 'price_cents': 0}]),
                                         _item('Café ☕ especial', 1, 3000)],
                      subtotal_cents=11000, payment_type='CARD'), False, False),
    'notes with newline': (dict(_BASE, line_items=[_item('Michelada', 1, 6000, notes='sin hielo\nmuy frio'),
                                                    _item('Tacos', 1, 9000, notes='sin cebolla\r\nsin cilantro')],
                                subtotal_cents=15000, payment_type='CARD'), False, False),
    'pre-bill': (dict(_BASE, line_items=[_item('Cerveza', 3, 4500)], subtotal_cents=13500,
                      closed_at=None), True, False),
    'reprint': (dict(_BASE, line_items=[_item('Cerveza', 1, 4500)], subtotal_cents=4500,
                     payment_type='CASH', tendered_cents=5000), False, True),
}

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
    return db.session.execute(text(sql), kw).scalar()


app = create_app()
app.config['TESTING'] = True
client = app.test_client()

with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    mgr = User.query.filter_by(role='MANAGER', is_active=True).first()
    wtr = User.query.filter_by(role='WAITER', is_active=True).first()
    uid = adm.id

    def hdr(u):
        return {'Authorization': 'Bearer ' + create_access_token(
            identity=u.id, additional_claims={'role': u.role, 'name': u.name})}

    HA, HM, HW = hdr(adm), hdr(mgr), hdr(wtr)

    orig = Setting.query.get('printing.mode')
    orig_value = orig.value if orig else None
    made = {'tickets': [], 'items': [], 'cats': []}
    real_spawn = tickets_mod._spawn_auto_print_chit
    # Never reach a real print agent, whatever the environment says.
    real_agent_url = tickets_mod.PRINT_AGENT_URL
    tickets_mod.PRINT_AGENT_URL = 'http://127.0.0.1:9'
    chit_calls = []
    try:
        # Start with no printing.mode row.
        if orig:
            db.session.delete(orig)
            db.session.commit()

        tid = str(uuid.uuid4())
        db.session.execute(text(
            "INSERT INTO tickets (id, status, opened_by, ticket_type) VALUES (:i, 'CLOSED', :u, 'TABLE')"),
            {'i': tid, 'u': uid})
        made['tickets'].append(tid)
        db.session.commit()

        def jobs():
            return scalar("SELECT count(*) FROM print_jobs WHERE ticket_id = :t", t=tid)

        def put(headers, value):
            return client.put('/api/v1/settings/printing.mode', headers=headers, json={'value': value})

        # 1.1
        r = client.get('/api/v1/settings/printing.mode', headers=HW)
        check("1.1 GET printing.mode with no row -> 'printer'",
              r.status_code == 200 and r.get_json().get('value') == 'printer', str(r.get_json()))

        # 1.2
        r = put(HM, 'screen')
        check('1.2 manager PUT printing.mode -> 403', r.status_code == 403, str(r.status_code))

        # 1.3
        r = put(HA, 'paper')
        j = r.get_json() or {}
        check("1.3a owner PUT 'paper' -> 422 VALIDATION",
              r.status_code == 422 and j.get('error') == 'VALIDATION'
              and j.get('message') == 'Modo de impresión: "printer" o "screen"', str(j))
        r = put(HA, 'screen')
        check("1.3b owner PUT 'screen' -> 200", r.status_code == 200, str(r.status_code))
        check("1.3c print_mode() is 'screen'", settings_svc.print_mode() == 'screen')

        # 1.4
        before = jobs()
        r = client.post(f'/api/v1/tickets/{tid}/print', headers=HW, json={})
        check("1.4 screen: print as waiter -> 200 {'ok': True, 'mode': 'screen'}, no PrintJob",
              r.status_code == 200 and r.get_json() == {'ok': True, 'mode': 'screen'} and jobs() == before,
              str(r.get_json()))

        # 1.5
        before = jobs()
        audits = AuditLog.query.filter_by(action='RECEIPT_REPRINT_SCREEN', entity_id=tid).count()
        r = client.post(f'/api/v1/tickets/{tid}/reprint', headers=HW, json={'manager_id': mgr.id})
        db.session.expire_all()
        audits2 = AuditLog.query.filter_by(action='RECEIPT_REPRINT_SCREEN', entity_id=tid).count()
        check("1.5a screen: reprint with manager_id -> 200 mode 'screen', no PrintJob, one audit row",
              r.status_code == 200 and r.get_json().get('mode') == 'screen'
              and jobs() == before and audits2 == audits + 1, str(r.get_json()))
        last = (AuditLog.query.filter_by(action='RECEIPT_REPRINT_SCREEN', entity_id=tid)
                .order_by(AuditLog.created_at.desc()).first())
        check('1.5c screen: audit after_state.approved_by is the manager id',
              last is not None and (last.after_state or {}).get('approved_by') == mgr.id,
              str(last.after_state if last else None))
        r = client.post(f'/api/v1/tickets/{tid}/reprint', headers=HW, json={})
        check('1.5b screen: reprint without manager_id -> 401',
              r.status_code == 401, str(r.status_code))

        # 1.6
        check('1.6a screen: should_print KITCHEN and BAR are False',
              settings_svc.should_print('KITCHEN') is False and settings_svc.should_print('BAR') is False)
        cat = MenuCategory(name='ZZ Preview Kitchen', routing='KITCHEN')
        db.session.add(cat)
        db.session.flush()
        mi = MenuItem(category_id=cat.id, name='ZZ Preview Dish', price_cents=5000)
        db.session.add(mi)
        db.session.flush()
        made['cats'].append(cat.id)
        made['items'].append(mi.id)
        if not scalar("SELECT 1 FROM cash_sessions WHERE status = 'OPEN'"):
            db.session.execute(text("""INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at)
                                       VALUES (gen_random_uuid()::text, CURRENT_DATE, 'OPEN', 0, :u, now())"""), {'u': uid})
        db.session.commit()
        t2 = client.post('/api/v1/tickets', headers=HA, json={'ticket_type': 'EXPRESS'}).get_json()['id']
        made['tickets'].append(t2)

        tickets_mod._spawn_auto_print_chit = lambda *a, **k: chit_calls.append((a, k))
        r = client.post(f'/api/v1/tickets/{t2}/items', headers=HA, json={'menu_item_id': mi.id, 'quantity': 1})
        client.post(f'/api/v1/tickets/{t2}/send-order', headers=HA)
        db.session.expire_all()
        li = TicketLineItem.query.filter_by(ticket_id=t2).first()
        check('1.6b screen: KITCHEN item stays in the queue (SENT) and no chit thread starts',
              r.status_code == 201 and li is not None and li.status == 'SENT' and not chit_calls,
              f'add={r.status_code} status={li.status if li else None} chits={len(chit_calls)}')

        # 1.7
        r = put(HA, 'printer')
        check("1.7a owner PUT 'printer' -> 200 and should_print('KITCHEN') True again",
              r.status_code == 200 and settings_svc.should_print('KITCHEN') is True)
        before = jobs()
        r = client.post(f'/api/v1/tickets/{tid}/print', headers=HW, json={})
        db.session.expire_all()
        newest = PrintJob.query.filter_by(ticket_id=tid).order_by(PrintJob.created_at.desc()).first() \
            if hasattr(PrintJob, 'created_at') else PrintJob.query.filter_by(ticket_id=tid).first()
        check("1.7b printer: POST /print creates a PrintJob, not PRINTED, response has no 'mode'",
              r.status_code >= 500 and jobs() == before + 1 and newest is not None and newest.status != 'PRINTED'
              and 'mode' not in (r.get_json() or {}), f'{r.status_code} {r.get_json()}')

        # ---- Section 2: layout port vs the real print agent ----
        agent = _load_print_agent()
        got_by_name = {}
        mid_changes = {}
        for name, (p, u, r) in FIXTURES.items():
            ch = []
            want = escpos_lines(agent.format_receipt_escpos(p, unpaid=u, reprint=r), ch)
            mid_changes[name] = (ch, want)
            got = receipt_layout_svc.render(p, unpaid=u, reprint=r)
            got_by_name[name] = got
            check(f'2.1 {name}: preview == agent, line by line ({len(want)} lines)', want == got,
                  diff_detail(want, got))

        # 2.1b the walker saw no hidden mid-line style change, except the box's middle row
        others = {n: c for n, (c, _) in mid_changes.items() if c and n != 'pre-bill'}
        pc, pw = mid_changes['pre-bill']
        box_ok = bool(pc) and all(
            pw[k]['text'].startswith('\u2502') and '! CUENTA NO PAGADA !' in pw[k]['text'] and kind == 'bold'
            for k, kind in pc)
        check('2.1b mid-line style changes: only the box middle row of the pre-bill',
              not others and box_ok, f'others={others} prebill={pc}')

        # 2.2
        p, u, r = FIXTURES['cash']
        base = got_by_name['cash']
        named = receipt_layout_svc.render(p, unpaid=u, reprint=r, venue_name='Mi Billar')
        diffs = [k for k in range(len(base)) if base[k] != named[k]]
        check("2.2a short venue_name changes only the first bold+double line",
              len(base) == len(named) and diffs == [0] and named[0]['text'] == 'Mi Billar'
              and named[0]['bold'] and named[0]['double'], str(diffs))
        longname = 'Billar y Cantina Los Compadres de Guadalajara Centro'
        wrapped = receipt_layout_svc.render(p, unpaid=u, reprint=r, venue_name=longname)
        head = [l for l in wrapped[:len(wrapped) - len(base) + 1]]
        check('2.2b long venue_name: wrapped lines replace the single header line, rest equal',
              len(head) > 1 and wrapped[len(head):] == base[1:]
              and all(l['bold'] and l['double'] and l['align'] == 'center' and len(l['text']) <= 16 for l in head)
              and ' '.join(l['text'] for l in head) == longname, str([l['text'] for l in head]))
        hard = receipt_layout_svc.render(p, venue_name='X' * 40)
        check('2.2c a single word over 16 characters is cut into 16-character pieces',
              [l['text'] for l in hard[:3]] == ['X' * 16, 'X' * 16, 'X' * 8], str([l['text'] for l in hard[:3]]))

        # 2.3-2.5 on a closed ticket by SQL
        t3 = str(uuid.uuid4())
        db.session.execute(text(
            "INSERT INTO tickets (id, status, opened_by, ticket_type) VALUES (:i, 'CLOSED', :u, 'TABLE')"),
            {'i': t3, 'u': uid})
        made['tickets'].append(t3)
        db.session.commit()
        from app.services import venue_svc
        venue_name = venue_svc.get_venue()['name']
        url3 = f'/api/v1/tickets/{t3}/receipt-preview'

        r = client.get(url3, headers=HW)
        j = r.get_json() or {}
        lines = j.get('lines') or []
        first_bold = next((l for l in lines if l.get('bold') and l.get('double')), {})
        check('2.3 waiter GET receipt-preview -> 200, width 32, venue name first, no line over 32',
              r.status_code == 200 and j.get('width') == 32 and first_bold.get('text') == venue_name
              and lines and all(len(l['text']) <= 32 for l in lines), str(r.status_code))

        # 2.3b long venue name from the setting
        vrow = Setting.query.get('venue.name')
        vorig = vrow.value if vrow else None
        long_venue = 'Billar y Cantina Los Compadres de Guadalajara Centro'
        try:
            if vrow:
                vrow.value = long_venue
            else:
                db.session.add(Setting(key='venue.name', value=long_venue))
            db.session.commit()
            g.pop('_venue', None)  # the test shares one app context, so g caches the venue
            r = client.get(url3, headers=HW)
            lines = (r.get_json() or {}).get('lines') or []
            check('2.3b long venue name: double lines <= 16, all other lines <= 32',
                  r.status_code == 200 and sum(1 for l in lines if l['double']) > 1
                  and all(len(l['text']) <= (16 if l['double'] else 32) for l in lines),
                  str([l['text'] for l in lines if l['double']]))
        finally:
            db.session.rollback()
            vrow = Setting.query.get('venue.name')
            if vorig is None:
                if vrow:
                    db.session.delete(vrow)
            elif vrow:
                vrow.value = vorig
            db.session.commit()
            g.pop('_venue', None)

        # 2.4
        r = client.get(url3 + '?unpaid=true', headers=HW)
        texts = [l['text'] for l in (r.get_json() or {}).get('lines', [])]
        check("2.4a ?unpaid=true has 'SUGERENCIA DE PROPINA'",
              r.status_code == 200 and 'SUGERENCIA DE PROPINA' in texts)
        r = client.get(url3 + '?reprint=true', headers=HW)
        texts = [l['text'] for l in (r.get_json() or {}).get('lines', [])]
        check("2.4b ?reprint=true has '--- REIMPRESION ---'",
              r.status_code == 200 and '--- REIMPRESION ---' in texts)

        # 2.5
        r = client.get(url3)
        check('2.5a no token -> 401', r.status_code == 401, str(r.status_code))
        r = client.get(f'/api/v1/tickets/{uuid.uuid4()}/receipt-preview', headers=HW)
        check('2.5b unknown ticket -> 404', r.status_code == 404, str(r.status_code))
    except Exception as e:
        check('no unexpected exception', False, repr(e))
    finally:
        tickets_mod._spawn_auto_print_chit = real_spawn
        tickets_mod.PRINT_AGENT_URL = real_agent_url
        db.session.rollback()
        try:
            for t in made['tickets']:
                db.session.execute(text("DELETE FROM print_jobs WHERE ticket_id = :t"), {'t': t})
                db.session.execute(text("DELETE FROM audit_log WHERE entity_id = :t"), {'t': t})
                db.session.execute(text("DELETE FROM ticket_line_items WHERE ticket_id = :t"), {'t': t})
                db.session.execute(text("DELETE FROM tickets WHERE id = :t"), {'t': t})
            for m in made['items']:
                db.session.execute(text("DELETE FROM menu_items WHERE id = :m"), {'m': m})
            for c in made['cats']:
                db.session.execute(text("DELETE FROM menu_categories WHERE id = :c"), {'c': c})
            row = Setting.query.get('printing.mode')
            if orig_value is None:
                if row:
                    db.session.delete(row)
            elif row:
                row.value = orig_value
            else:
                db.session.add(Setting(key='printing.mode', value=orig_value))
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print('cleanup problem:', repr(e))

print(f'\n{passed} passed, {failed} failed')
sys.exit(1 if failed else 0)
