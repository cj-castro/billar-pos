"""Loyalty core: schema, constraints, settings guard, factory template (Task 1,
section 1); reward links, PIN apply and discount math (Task 3, section 3);
close/cancel hooks, the outbox sender and the scheduler job (Task 4, section 4).

COMMITS. Refuses to run unless DATABASE_URL names a database containing
"scratch". Cleans up its own rows. Run (inside the backend image):

    FLASK_APP=wsgi.py python -m tests.test_loyalty_core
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
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.user import User  # noqa: E402

API = '/api/v1'
REFUSAL = 'La lealtad se configura en Configuración → Lealtad.'
passed = failed = 0


def check(label, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}" + (f"  -- {detail}" if detail else ''))
    else:
        failed += 1
        print(f"FAIL  {label}" + (f"  -- {detail}" if detail else ''))


app = create_app()
app.config['TESTING'] = True
client = app.test_client()


def rejects(sql, kw=None):
    """True if the statement raises IntegrityError (and leaves nothing behind)."""
    db.session.rollback()
    try:
        db.session.execute(text(sql), kw or {})
        db.session.commit()
        return False
    except IntegrityError:
        db.session.rollback()
        return True


with app.app_context():
    def scalar(sql, **kw):
        db.session.rollback()
        return db.session.execute(text(sql), kw).scalar()

    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    mgr = User.query.filter_by(role='MANAGER', is_active=True).first()

    def tok(u, role):
        return {'Authorization': 'Bearer ' + create_access_token(
            identity=u.id, additional_claims={'role': role, 'name': u.name})}
    HA, HM = tok(adm, 'ADMIN'), tok(mgr, 'MANAGER')

    tag = f'T1-{uuid.uuid4().hex[:8]}'
    ticket_id = str(uuid.uuid4())
    red_ids = []

    try:
        # 1.1 tables exist, CHECKs reject bad shapes, accept good ones
        for t in ('loyalty_reward_links', 'ticket_loyalty_redemptions', 'loyalty_outbox'):
            check(f'1.1 table {t} exists',
                  scalar("SELECT to_regclass(:t)", t=t) is not None)

        def link(kind, **f):
            cols = dict(pct=None, amount_cents=None, cap_cents=None, free_minutes=None,
                        item_ids=None, category_id=None)
            cols.update(f)
            return ("INSERT INTO loyalty_reward_links (reward_id, title, kind, pct, amount_cents,"
                    " cap_cents, free_minutes, item_ids, category_id) VALUES (:rid, 't', :k, :pct,"
                    " :amount_cents, :cap_cents, :free_minutes, :item_ids, :category_id)"), \
                dict(rid=f'{tag}-{uuid.uuid4().hex[:6]}', k=kind, **cols)

        check('1.1 PRODUCT link without item_ids or category is rejected',
              rejects(*link('PRODUCT', pct=10)))
        check('1.1 PRODUCT link with both pct and amount is rejected',
              rejects(*link('PRODUCT', pct=10, amount_cents=500, item_ids='["a"]')))
        check('1.1 PRODUCT link with pct and item_ids is accepted',
              not rejects(*link('PRODUCT', pct=10, item_ids='["a"]')))
        check('1.1 POOL link with 0 minutes is rejected',
              rejects(*link('POOL', free_minutes=0)))
        check('1.1 POOL link with 601 minutes is rejected',
              rejects(*link('POOL', free_minutes=601)))
        check('1.1 POOL link with 30 minutes is accepted',
              not rejects(*link('POOL', free_minutes=30)))
        check('1.1 BILL link with neither pct nor amount is rejected',
              rejects(*link('BILL')))
        check('1.1 BILL link with negative cap is rejected',
              rejects(*link('BILL', pct=10, cap_cents=-1)))
        check('1.1 BILL link with pct 101 is rejected',
              rejects(*link('BILL', pct=101)))
        check('1.1 BILL link with amount and cap is accepted',
              not rejects(*link('BILL', amount_cents=2000, cap_cents=0)))
        check('1.1 unknown kind is rejected', rejects(*link('OTHER', pct=10)))

        # 1.2 active canje_id is unique; a RELEASED one does not block
        db.session.execute(text(
            "INSERT INTO tickets (id, status, opened_by, ticket_type) "
            "VALUES (:t, 'VOID', :u, 'TABLE')"), {'t': ticket_id, 'u': adm.id})
        db.session.commit()

        def redemption(canje, status):
            rid = str(uuid.uuid4())
            red_ids.append(rid)
            return ("INSERT INTO ticket_loyalty_redemptions (id, ticket_id, canje_id, pin, kind,"
                    " status, created_by) VALUES (:id, :t, :c, '123456', 'BILL', :s, :u)"), \
                dict(id=rid, t=ticket_id, c=canje, s=status, u=adm.id)

        c1 = f'{tag}-c1'
        check('1.2 first LINKED redemption is accepted', not rejects(*redemption(c1, 'LINKED')))
        check('1.2 second active redemption with the same canje_id is rejected',
              rejects(*redemption(c1, 'CONSUMED')))
        check('1.2 a RELEASED one with the same canje_id is accepted',
              not rejects(*redemption(c1, 'RELEASED')))
        check('1.2 NULL canje_id may repeat (offline-unconfirmed)',
              not rejects(*redemption(None, 'UNCONFIRMED'))
              and not rejects(*redemption(None, 'UNCONFIRMED')))
        check('1.2 unknown status is rejected', rejects(*redemption(f'{tag}-c2', 'BOGUS')))

        # outbox: action check + bigserial id
        ok_rid = red_ids[0]
        check('1.2 outbox rejects an unknown action',
              rejects("INSERT INTO loyalty_outbox (redemption_id, action) VALUES (:r, 'nope')",
                      {'r': ok_rid}))
        check('1.2 outbox accepts consume with defaults',
              not rejects("INSERT INTO loyalty_outbox (redemption_id, action) VALUES (:r, 'consume')",
                          {'r': ok_rid}))
        check('1.2 outbox attempts default to 0',
              scalar("SELECT attempts FROM loyalty_outbox WHERE redemption_id = :r", r=ok_rid) == 0)

        # 1.3 settings guard
        r = client.get(f'{API}/settings/loyalty.api_key', headers=HA)
        check('1.3 GET loyalty.api_key as ADMIN -> 403', r.status_code == 403,
              f'{r.status_code}')
        r = client.get(f'{API}/settings/loyalty.api_key', headers=HM)
        check('1.3 GET loyalty.api_key as MANAGER -> 403', r.status_code == 403)
        r = client.put(f'{API}/settings/loyalty.enabled', headers=HA, json={'value': 'true'})
        j = r.get_json(silent=True) or {}
        check('1.3 PUT loyalty.enabled as ADMIN -> 403 FORBIDDEN with message',
              r.status_code == 403 and j.get('error') == 'FORBIDDEN' and j.get('message') == REFUSAL,
              f'{r.status_code} {j}')
        r = client.patch(f'{API}/settings/loyalty.base_url', headers=HA, json={'value': 'http://x'})
        check('1.3 PATCH loyalty.base_url as ADMIN -> 403', r.status_code == 403)
        r = client.put(f'{API}/settings/loyalty.enabled', headers=HM, json={'value': 'true'})
        check('1.3 PUT loyalty.enabled as MANAGER -> 403 with the same message',
              r.status_code == 403 and (r.get_json(silent=True) or {}).get('message') == REFUSAL)
        check('1.3 the refused write stored nothing',
              scalar("SELECT count(*) FROM settings WHERE key LIKE 'loyalty.%'") == 0)

        # 1.4 migration recorded
        check('1.4 schema_migrations has version 060',
              scalar("SELECT count(*) FROM schema_migrations WHERE version = '060'") == 1)

        # 1.5 factory template wipes loyalty
        ft = (Path(__file__).resolve().parents[2] / 'scripts' / 'deploy' / 'factory_template.sql').read_text()
        check("1.5 factory template deletes loyalty.% settings",
              "DELETE FROM settings WHERE key LIKE 'loyalty.%'" in ft)
        trunc = ft.split('TRUNCATE TABLE', 1)[1].split('RESTART IDENTITY', 1)[0]
        for t in ('loyalty_reward_links', 'ticket_loyalty_redemptions', 'loyalty_outbox'):
            check(f'1.5 factory TRUNCATE list has {t}', t in trunc)

        # Ticket relationship
        from app.models.ticket import Ticket
        t = db.session.get(Ticket, ticket_id)
        check('1.6 Ticket.loyalty_redemptions lists its redemptions',
              len(t.loyalty_redemptions) == 4,
              f'{len(t.loyalty_redemptions)}')
    finally:
        db.session.rollback()
        db.session.execute(text("DELETE FROM loyalty_outbox WHERE redemption_id = ANY(:ids)"), {'ids': red_ids})
        db.session.execute(text("DELETE FROM ticket_loyalty_redemptions WHERE ticket_id = :t"), {'t': ticket_id})
        db.session.execute(text("DELETE FROM tickets WHERE id = :t"), {'t': ticket_id})
        db.session.execute(text("DELETE FROM loyalty_reward_links WHERE reward_id LIKE :p"), {'p': f'{tag}-%'})
        db.session.commit()


# ═════ Section 3 (Task 3): reward links, PIN apply, discount math ═════════════
# frequenteasy is faked by swapping loyalty_client.client_from_settings.
import json  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

from app.models.audit import AuditLog  # noqa: E402
from app.models.inventory import InsumoBase, InventoryItem  # noqa: E402
from app.models.loyalty import LoyaltyOutbox, LoyaltyRewardLink, TicketLoyaltyRedemption  # noqa: E402
from app.models.menu import MenuCategory, MenuItem  # noqa: E402
from app.models.resource import Resource  # noqa: E402
from app.models.setting import Setting  # noqa: E402
from app.models.promotion import Promotion  # noqa: E402
from app.models.ticket import LineItemPromotion  # noqa: E402
from app.models.ticket import PoolTimerSession, Ticket  # noqa: E402
from app.services import billing, loyalty_client, loyalty_svc, ticket_ops_svc  # noqa: E402
from app.services.loyalty_client import FrequenteasyDown, FrequenteasyError  # noqa: E402
from app.services.loyalty_svc import LoyaltyRefusal  # noqa: E402

MSG = {
    'PIN_INVALIDO': 'El PIN debe tener 6 dígitos.',
    'PIN_NO_ENCONTRADO': 'No existe ese PIN.',
    'YA_APLICADO': 'Ese PIN ya está aplicado en otra cuenta.',
    'NO_PENDIENTE': 'Ese canje venció o fue cancelado.',
    'SIN_LIGAR': 'Liga esta recompensa en Configuración → Lealtad.',
    'TICKET_NO_ADMITE': 'Las cuentas de entrega y de personal no aceptan recompensas.',
    'SIN_MESA': 'Esta recompensa es de tiempo de billar y la cuenta no tiene mesa.',
    'FRECUENTEASY_NO_RESPONDE': 'frequenteasy no responde.',
}


class FakeFE:
    """Stands in for loyalty_client.Client; records every call."""

    def __init__(self):
        self.canjes = {}
        self.calls = []
        self.down = False

    def add(self, pin, reward_id, titulo, nombre='María López', estado='pendiente', ref=None):
        self.canjes[pin] = {'id': f'canje-{pin}-{uuid.uuid4().hex[:6]}', 'pin': pin,
                            'estado': estado, 'cliente': {'nombre': nombre},
                            'recompensa': {'id': reward_id, 'titulo': titulo},
                            'venceEn': None, 'referenciaExterna': ref}
        return self.canjes[pin]

    def aplicados(self):
        return [c for c in self.calls if c[0] == 'aplicar']

    def lookup(self, pin):
        self.calls.append(('lookup', pin))
        if self.down:
            raise FrequenteasyDown('frequenteasy no responde (Timeout)')
        c = self.canjes.get(pin)
        if c is None:
            raise FrequenteasyError(404, 'PIN_NO_ENCONTRADO', 'No existe.')
        return json.loads(json.dumps(c))

    def apply(self, canje_id, ref):
        self.calls.append(('aplicar', canje_id, ref))
        if self.down:
            raise FrequenteasyDown('down')
        for c in self.canjes.values():
            if c['id'] == canje_id:
                if c['estado'] == 'aplicado' and c['referenciaExterna'] != ref:
                    raise FrequenteasyError(409, 'YA_APLICADO', 'x')
                if c['estado'] not in ('pendiente', 'aplicado'):
                    raise FrequenteasyError(409, 'NO_PENDIENTE', 'x')
                c['estado'], c['referenciaExterna'] = 'aplicado', ref
                return json.loads(json.dumps(c))
        raise FrequenteasyError(404, 'NO_ENCONTRADO', 'x')

    def release(self, canje_id):
        self.calls.append(('liberar', canje_id))
        return {}

    def consume(self, canje_id):
        self.calls.append(('consumir', canje_id))
        return {}

    def rewards(self):
        self.calls.append(('recompensas',))
        return []


with app.app_context():
    fe = FakeFE()
    _orig_client = loyalty_client.client_from_settings
    loyalty_client.client_from_settings = lambda: fe

    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    mgr = User.query.filter_by(role='MANAGER', is_active=True).first()
    waiter = User.query.filter_by(role='WAITER', is_active=True).first()
    HA = {'Authorization': 'Bearer ' + create_access_token(
        identity=adm.id, additional_claims={'role': 'ADMIN', 'name': adm.name})}
    t3 = f'T3-{uuid.uuid4().hex[:6]}'
    ticket_ids, menu_ids, res_ids = [], [], []

    def set_setting(key, value):
        row = db.session.get(Setting, key)
        if row is None:
            db.session.add(Setting(key=key, value=value))
        else:
            row.value = value
        db.session.commit()

    def tk(tid):
        db.session.expire_all()
        return db.session.get(Ticket, tid)

    def reds(tid):
        db.session.expire_all()
        return (TicketLoyaltyRedemption.query.filter_by(ticket_id=tid)
                .order_by(TicketLoyaltyRedemption.created_at).all())

    def new_ticket(ttype='EXPRESS', resource_id=None, status='OPEN', **kw):
        t = Ticket(resource_id=resource_id, status=status, opened_by=adm.id,
                   ticket_type=ttype, **kw)
        db.session.add(t)
        db.session.commit()
        ticket_ids.append(t.id)
        return t

    def add(tid, menu_id, qty=1):
        r = client.post(f'{API}/tickets/{tid}/items', headers=HA,
                        json={'menu_item_id': menu_id, 'quantity': qty})
        if r.status_code not in (200, 201):
            raise RuntimeError(f'add_item {r.status_code} {r.get_json()}')
        return r.get_json()['id']

    def apply(tid, pin, user=None):
        r = loyalty_svc.apply_pin(tk(tid), pin, (user or mgr).id)
        db.session.commit()
        return r

    try:
        # ── fixtures: own categories, items, stock, a pool table ────────────
        cat_beer = MenuCategory(name=f'{t3} Cervezas', routing='BAR')
        cat_ckt = MenuCategory(name=f'{t3} Cócteles', routing='BAR')
        cat_food = MenuCategory(name=f'{t3} Comida', routing='KITCHEN')
        db.session.add_all([cat_beer, cat_ckt, cat_food])
        db.session.flush()
        inv_beer = InventoryItem(name=f'ZZ {t3} beer', unit='bottle', base_unit_key='botella',
                                 category='drinks', stock_quantity=0)
        inv_oos = InventoryItem(name=f'ZZ {t3} oos', unit='bottle', base_unit_key='botella',
                                category='drinks', stock_quantity=0)
        db.session.add_all([inv_beer, inv_oos])
        db.session.flush()
        beer = MenuItem(category_id=cat_beer.id, name=f'ZZ {t3} Cerveza', price_cents=6000)
        oos = MenuItem(category_id=cat_beer.id, name=f'ZZ {t3} Agotada', price_cents=7000)
        gone = MenuItem(category_id=cat_beer.id, name=f'ZZ {t3} Inactiva', price_cents=7000,
                        is_active=False)
        ckt = MenuItem(category_id=cat_ckt.id, name=f'ZZ {t3} Mojito', price_cents=2500)
        food = MenuItem(category_id=cat_food.id, name=f'ZZ {t3} Parrillada', price_cents=80000)
        db.session.add_all([beer, oos, gone, ckt, food])
        db.session.flush()
        menu_ids += [beer.id, oos.id, gone.id, ckt.id, food.id]
        db.session.add_all([
            InsumoBase(menu_item_id=beer.id, inventory_item_id=inv_beer.id, quantity=1,
                       deduction_unit_key='botella'),
            InsumoBase(menu_item_id=oos.id, inventory_item_id=inv_oos.id, quantity=1,
                       deduction_unit_key='botella'),
        ])
        db.session.execute(text("SELECT fn_count_adjustment(:i, 50, :u, 'test loyalty')"),
                           {'i': inv_beer.id, 'u': adm.id})
        pool_res = Resource(code=f'L{uuid.uuid4().hex[:6]}', name=f'{t3} Mesa billar',
                            type='POOL_TABLE', status='AVAILABLE')
        pool_res2 = Resource(code=f'L{uuid.uuid4().hex[:6]}', name=f'{t3} Mesa billar 2',
                             type='POOL_TABLE', status='AVAILABLE')
        pool_res3 = Resource(code=f'L{uuid.uuid4().hex[:6]}', name=f'{t3} Mesa billar 3',
                             type='POOL_TABLE', status='AVAILABLE')
        db.session.add_all([pool_res, pool_res2, pool_res3])
        # Inactive, so it never applies by itself; tests write its rows by hand.
        hh = Promotion(name=f'{t3} Happy hour', promo_type='HAPPY_HOUR', discount_type='PERCENTAGE',
                       discount_value=50, is_active=False)
        db.session.add(hh)
        if not db.session.execute(text("SELECT 1 FROM cash_sessions WHERE status = 'OPEN'")).scalar():
            db.session.execute(text(
                "INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at)"
                " VALUES (gen_random_uuid()::text, CURRENT_DATE, 'OPEN', 0, :u, now())"), {'u': adm.id})
        db.session.commit()
        res_ids += [pool_res.id, pool_res2.id, pool_res3.id]
        HH = hh.id
        BEER, OOS, GONE, CKT, FOOD = beer.id, oos.id, gone.id, ckt.id, food.id
        POOL_RES, POOL_RES2, POOL_RES3 = pool_res.id, pool_res2.id, pool_res3.id
        oos_names = f'{oos.name}, {gone.name}'  # both products of the link, by name
        CAT_CKT = cat_ckt.id

        R_BEER, R_CKT, R_BILL, R_POOL, R_OOS, R_NOLINK = (
            f'{t3}-{n}' for n in ('beer', 'ckt', 'bill', 'pool', 'oos', 'nolink'))

        # ── 3.1 disabled ⇒ LOYALTY_DISABLED, totals unchanged ──────────────
        t1 = new_ticket()
        t1_id = t1.id
        add(t1_id, BEER)
        before = tk(t1_id).total_cents
        fe.add('111111', R_BEER, '1 cerveza gratis')
        try:
            apply(t1_id, '111111')
            check('3.1 disabled: apply raises LOYALTY_DISABLED', False, 'no refusal')
        except LoyaltyRefusal as e:
            db.session.rollback()
            check('3.1 disabled: apply raises LOYALTY_DISABLED', e.code == 'LOYALTY_DISABLED', e.code)
        check('3.1 disabled: frequenteasy never called', fe.calls == [], f'{fe.calls}')
        check('3.1 disabled: totals unchanged, no redemption row',
              tk(t1_id).total_cents == before == 6000 and reds(t1_id) == [],
              f'{tk(t1_id).total_cents}')
        check('3.1 is_enabled() is False when the setting is absent', loyalty_svc.is_enabled() is False)
        set_setting('loyalty.enabled', 'true')
        check('3.1 is_enabled() is True once loyalty.enabled = true', loyalty_svc.is_enabled() is True)

        # ── 3.0 save_link validation (LINK_INVALIDO before any IntegrityError) ─
        def link_refused(*a, **kw):
            try:
                loyalty_svc.save_link(*a, **kw)
                db.session.commit()
                return False
            except LoyaltyRefusal as e:
                db.session.rollback()
                return e.code == 'LINK_INVALIDO' and bool(e.message)
        check('3.0 PRODUCT without items or category -> LINK_INVALIDO',
              link_refused(f'{t3}-bad1', 'x', 'PRODUCT', pct=100))
        check('3.0 PRODUCT with pct and amount -> LINK_INVALIDO',
              link_refused(f'{t3}-bad2', 'x', 'PRODUCT', pct=100, amount_cents=100, item_ids=[BEER]))
        check('3.0 PRODUCT with an unknown item -> LINK_INVALIDO',
              link_refused(f'{t3}-bad3', 'x', 'PRODUCT', pct=100, item_ids=['nope']))
        check('3.0 POOL with 0 minutes -> LINK_INVALIDO',
              link_refused(f'{t3}-bad4', 'x', 'POOL', free_minutes=0))
        check('3.0 POOL with a pct -> LINK_INVALIDO',
              link_refused(f'{t3}-bad5', 'x', 'POOL', free_minutes=30, pct=10))
        check('3.0 BILL percentage with a maximum of $0 -> LINK_INVALIDO (the maximum must be > 0)',
              link_refused(f'{t3}-bad-cap0', 'x', 'BILL', pct=10, cap_cents=0))
        check('3.0 BILL with pct 101 -> LINK_INVALIDO',
              link_refused(f'{t3}-bad6', 'x', 'BILL', pct=101))
        check('3.0 BILL with a negative cap -> LINK_INVALIDO',
              link_refused(f'{t3}-bad7', 'x', 'BILL', pct=10, cap_cents=-1))
        check('3.0 unknown kind -> LINK_INVALIDO', link_refused(f'{t3}-bad8', 'x', 'GIFT', pct=10))
        check('3.0 BILL amount with a cap -> LINK_INVALIDO (a cap is for a percentage only)',
              link_refused(f'{t3}-bad9', 'x', 'BILL', amount_cents=3000, cap_cents=5000))
        check('3.0 BILL percentage with a cap is accepted',
              not link_refused(f'{t3}-ok-bill', 'x', 'BILL', pct=10, cap_cents=5000))
        check('3.0 nothing stored for refused links',
              LoyaltyRewardLink.query.filter(LoyaltyRewardLink.reward_id.like(f'{t3}-bad%')).count() == 0)
        R_BAMT, R_BPCT = f'{t3}-bamt', f'{t3}-bpct'
        loyalty_svc.save_link(R_BAMT, '$30 de la cuenta', 'BILL', amount_cents=3000)
        loyalty_svc.save_link(R_BPCT, '10% de la cuenta sin tope', 'BILL', pct=10)

        loyalty_svc.save_link(R_BEER, '1 cerveza gratis', 'PRODUCT', pct=100, item_ids=[BEER],
                              user_id=adm.id)
        loyalty_svc.save_link(R_CKT, '$30 en cóctel', 'PRODUCT', amount_cents=3000,
                              category_id=CAT_CKT)
        loyalty_svc.save_link(R_BILL, '10% de la cuenta', 'BILL', pct=10, cap_cents=5000)
        loyalty_svc.save_link(R_POOL, '30 min de billar', 'POOL', free_minutes=30)
        loyalty_svc.save_link(R_OOS, 'Agotada gratis', 'PRODUCT', pct=100, item_ids=[OOS, GONE])
        db.session.commit()
        check('3.0 valid links saved', {lk.reward_id for lk in loyalty_svc.get_links()}
              >= {R_BEER, R_CKT, R_BILL, R_POOL, R_OOS})
        check('3.0 save_link wrote an audit row when given a user',
              AuditLog.query.filter_by(action='LOYALTY_LINK_SAVED', entity_id=R_BEER).count() >= 1)

        # ── 3.2 happy path: 1 cerveza gratis ────────────────────────────────
        t2_id = new_ticket().id
        beer_line = add(t2_id, BEER)
        add(t2_id, CKT)
        fe.add('222222', R_BEER, '1 cerveza gratis')
        INV_BEER = inv_beer.id

        def beer_stock():
            db.session.expire_all()
            return db.session.get(InventoryItem, INV_BEER).stock_quantity
        stock_before = beer_stock()
        info = loyalty_svc.lookup_pin(tk(t2_id), '222222')
        check('3.2 lookup shows customer, reward and availability',
              info.get('customer_name') == 'María López' and info.get('reward_title') == '1 cerveza gratis'
              and info.get('available') is True and info.get('refusal') is None
              and (info.get('link') or {}).get('kind') == 'PRODUCT', f'{info}')
        check('3.2 lookup does not call aplicar', fe.aplicados() == [])
        r2 = apply(t2_id, '222222')
        r2_id = r2.id
        t = tk(t2_id)
        rr = reds(t2_id)
        check('3.2 redemption LINKED with snapshot', len(rr) == 1 and rr[0].status == 'LINKED'
              and rr[0].kind == 'PRODUCT' and rr[0].pct == 100 and rr[0].customer_name == 'María López'
              and rr[0].canje_id == fe.canjes['222222']['id'], f'{[(x.status, x.kind) for x in rr]}')
        check('3.2 discount = beer price, on the beer line',
              rr[0].discount_cents == 6000 and rr[0].target_line_item_id == beer_line,
              f'{rr[0].discount_cents} {rr[0].target_line_item_id}')
        check('3.2 ticket total reduced by the beer',
              t.subtotal_cents == 8500 and t.discount_cents == 6000 and t.total_cents == 2500,
              f'{t.subtotal_cents} {t.discount_cents} {t.total_cents}')
        check('3.2 fake saw aplicar with ref = ticket id',
              fe.aplicados() == [('aplicar', fe.canjes['222222']['id'], t2_id)], f'{fe.aplicados()}')
        check('3.2 audit LOYALTY_APPLIED', AuditLog.query.filter_by(
            action='LOYALTY_APPLIED', entity_id=t2_id).count() == 1)
        check('3.2 apply_pin returns the redemption', r2_id == rr[0].id)
        check('3.2 lookup + apply (stock check) leave stock untouched',
              beer_stock() == stock_before, f'{stock_before} -> {beer_stock()}')

        # ── 3.3 refusals: right code + message, never aplicar ───────────────
        def refusal(code, tid, pin, msg=None, user=None):
            n_ap = len(fe.aplicados())
            n_red = TicketLoyaltyRedemption.query.filter_by(ticket_id=tid).count()
            try:
                apply(tid, pin, user)
                return False, 'no refusal', None
            except LoyaltyRefusal as e:
                db.session.rollback()
                ok = (e.code == code and (msg is None or e.message == msg)
                      and len(fe.aplicados()) == n_ap
                      and TicketLoyaltyRedemption.query.filter_by(ticket_id=tid).count() == n_red)
                return ok, f'{e.code}: {e.message}', e

        t3a_id = new_ticket().id
        add(t3a_id, BEER)
        fe.add('333301', R_BEER, '1 cerveza gratis', estado='aplicado', ref='otra-cuenta')
        fe.add('333302', R_BEER, '1 cerveza gratis', estado='vencido')
        fe.add('333303', R_NOLINK, 'Sin ligar')
        fe.add('333304', R_OOS, 'Agotada gratis')
        fe.add('333305', R_POOL, '30 min de billar')
        fe.add('333306', R_BEER, '1 cerveza gratis')
        for label, code, tid, pin in [
            ('letters', 'PIN_INVALIDO', t3a_id, '12a456'),
            ('5 digits', 'PIN_INVALIDO', t3a_id, '12345'),
            ('unknown', 'PIN_NO_ENCONTRADO', t3a_id, '999999'),
            ('applied elsewhere', 'YA_APLICADO', t3a_id, '333301'),
            ('applied on another POS ticket', 'YA_APLICADO', t3a_id, '222222'),
            ('expired', 'NO_PENDIENTE', t3a_id, '333302'),
            ('not linked', 'SIN_LIGAR', t3a_id, '333303'),
        ]:
            ok, det, _ = refusal(code, tid, pin, MSG[code])
            check(f'3.3 {code} ({label})', ok, det)
        ok, det, _ = refusal('NO_DISPONIBLE', t3a_id, '333304', f'No hay disponible: {oos_names}.')
        check('3.3 NO_DISPONIBLE (out of stock + inactive item)', ok, det)
        for ttype, kw in (('DELIVERY', {'rappi_order_id': 'L-1', 'delivery_app': 'RAPPI'}),
                          ('STAFF', {'staff_user_id': adm.id, 'staff_reason': 'test'})):
            tt_id = new_ticket(ttype, **kw).id
            ok, det, _ = refusal('TICKET_NO_ADMITE', tt_id, '333306', MSG['TICKET_NO_ADMITE'])
            check(f'3.3 TICKET_NO_ADMITE on {ttype}', ok, det)
        tx_id = new_ticket('EXPRESS').id
        ok, det, _ = refusal('SIN_MESA', tx_id, '333305', MSG['SIN_MESA'])
        check('3.3 SIN_MESA (pool reward on EXPRESS)', ok, det)
        tc_id = new_ticket(status='CLOSED').id
        ok, det, _ = refusal('TICKET_NOT_OPEN', tc_id, '333306')
        check('3.3 TICKET_NOT_OPEN', ok, det)
        fe.down = True
        ok, det, e = refusal('FRECUENTEASY_NO_RESPONDE', t3a_id, '333306', MSG['FRECUENTEASY_NO_RESPONDE'])
        fe.down = False
        check('3.3 FRECUENTEASY_NO_RESPONDE', ok, det)
        offl = (getattr(e, 'extra', None) or {}).get('offline_rewards') or []
        beer_off = [o for o in offl if o.get('reward_id') == R_BEER]
        check('3.3 the down refusal carries offline_rewards with a Spanish summary',
              len(beer_off) == 1 and beer_off[0].get('summary') == '1 producto gratis'
              and set(beer_off[0]) == {'reward_id', 'title', 'summary'}, f'{beer_off}')
        summ = {o['reward_id']: o['summary'] for o in offl}
        check('3.3 summaries for amount, pool and bill rewards',
              summ.get(R_CKT) == '$30 de descuento en 1 producto'
              and summ.get(R_POOL) == '30 min de billar'
              and summ.get(R_BILL) == '10% de la cuenta (máx. $50)', f'{summ}')
        info = loyalty_svc.lookup_pin(tk(t3a_id), '333303')
        check('3.3 lookup of an unlinked reward returns the refusal, not an error',
              info.get('available') is False and (info.get('refusal') or {}).get('code') == 'SIN_LIGAR'
              and info.get('customer_name') == 'María López', f'{info}')
        ok, det, _ = refusal('FORBIDDEN', t3a_id, '333306', user=waiter)
        check('3.3 a waiter cannot apply a PIN (service-level guard)', ok, det)
        check('3.3 no aplicar call in any refusal case',
              fe.aplicados() == [('aplicar', fe.canjes['222222']['id'], t2_id)], f'{fe.aplicados()}')

        # ── 3.4 PRODUCT before the beer exists ──────────────────────────────
        t4_id = new_ticket().id
        add(t4_id, CKT)
        fe.add('444444', R_BEER, '1 cerveza gratis')
        apply(t4_id, '444444')
        rr = reds(t4_id)
        check('3.4 no beer yet: discount 0, no target',
              rr[0].discount_cents == 0 and rr[0].target_line_item_id is None
              and tk(t4_id).discount_cents == 0 and tk(t4_id).total_cents == 2500,
              f'{rr[0].discount_cents} {tk(t4_id).total_cents}')
        line4 = add(t4_id, BEER)
        rr = reds(t4_id)
        check('3.4 beer added: discount applies to it',
              rr[0].discount_cents == 6000 and rr[0].target_line_item_id == line4
              and tk(t4_id).total_cents == 2500, f'{rr[0].discount_cents} {tk(t4_id).total_cents}')

        # ── 3.5 amount reward on a cheaper item ─────────────────────────────
        t5_id = new_ticket().id
        add(t5_id, CKT)
        fe.add('555555', R_CKT, '$30 en cóctel')
        apply(t5_id, '555555')
        rr = reds(t5_id)
        check('3.5 $30 off a $25 cocktail -> discount 2500, total 0',
              rr[0].discount_cents == 2500 and tk(t5_id).total_cents == 0,
              f'{rr[0].discount_cents} {tk(t5_id).total_cents}')

        # ── 3.6 two PINs, one beer ⇒ one discount; second beer ⇒ two ─────────
        t6_id = new_ticket().id
        add(t6_id, BEER)
        fe.add('661111', R_BEER, '1 cerveza gratis')
        fe.add('662222', R_BEER, '1 cerveza gratis', nombre='Juan Pérez')
        apply(t6_id, '661111')
        apply(t6_id, '662222')
        rr = reds(t6_id)
        check('3.6 two PINs, one beer -> only one discount',
              sorted(x.discount_cents for x in rr) == [0, 6000] and tk(t6_id).discount_cents == 6000,
              f'{[x.discount_cents for x in rr]}')
        check('3.6 the earlier PIN gets the beer', rr[0].discount_cents == 6000)
        add(t6_id, BEER)
        rr = reds(t6_id)
        check('3.6 second beer -> two discounts on two different lines',
              [x.discount_cents for x in rr] == [6000, 6000]
              and rr[0].target_line_item_id != rr[1].target_line_item_id
              and tk(t6_id).discount_cents == 12000 and tk(t6_id).total_cents == 0,
              f'{[x.discount_cents for x in rr]} {tk(t6_id).total_cents}')
        t6b_id = new_ticket().id
        add(t6b_id, BEER, qty=2)
        for p in ('663333', '664444', '665555'):
            fe.add(p, R_BEER, '1 cerveza gratis')
            apply(t6b_id, p)
        rr = reds(t6b_id)
        check('3.6 a line of 2 beers carries at most 2 redemptions',
              [x.discount_cents for x in rr] == [6000, 6000, 0] and tk(t6b_id).discount_cents == 12000,
              f'{[x.discount_cents for x in rr]}')

        # ── 3.7 BILL 10% cap $50 on $800 food + pool ────────────────────────
        t7_id = new_ticket('TABLE', resource_id=POOL_RES).id
        add(t7_id, FOOD)
        now = datetime.now(timezone.utc)
        db.session.add(PoolTimerSession(ticket_id=t7_id, resource_id=POOL_RES,
                                        start_time=now - timedelta(hours=2), end_time=now,
                                        status='COMPLETED', billing_mode='PER_MINUTE',
                                        rate_cents=6000, charge_cents=12000))
        db.session.commit()
        fe.add('777001', R_BILL, '10% de la cuenta')
        apply(t7_id, '777001')
        t = tk(t7_id)
        rr = reds(t7_id)
        check('3.7 BILL 10% of $800 capped at $50 -> 5000; pool untouched',
              rr[0].discount_cents == 5000 and t.discount_cents == 5000 and t.pool_time_cents == 12000
              and t.total_cents == 80000 - 5000 + 12000,
              f'{rr[0].discount_cents} {t.discount_cents} {t.pool_time_cents} {t.total_cents}')
        t.manual_discount_pct = 10
        t.recalculate_totals()
        db.session.commit()
        t = tk(t7_id)
        check('3.7 manual 10% is taken on the reduced base (80000-5000)',
              t.discount_cents == 5000 + 7500 and t.total_cents == 80000 - 12500 + 12000,
              f'{t.discount_cents} {t.total_cents}')

        # ── 3.8 POOL 30 min ─────────────────────────────────────────────────
        t8_id = new_ticket('TABLE', resource_id=POOL_RES2).id
        start = datetime.now(timezone.utc) - timedelta(minutes=90)
        s8 = PoolTimerSession(ticket_id=t8_id, resource_id=POOL_RES2, start_time=start,
                              status='ACTIVE', billing_mode='PER_MINUTE', rate_cents=6000)
        db.session.add(s8)
        db.session.commit()
        s8_id = s8.id
        end = start + timedelta(minutes=90)
        sess = db.session.get(PoolTimerSession, s8_id)
        free0 = sess.effective_free_seconds(end)
        charge0 = ticket_ops_svc._charge(sess, end)['charge_cents']
        fe.add('888888', R_POOL, '30 min de billar')
        apply(t8_id, '888888')
        db.session.expire_all()
        sess = db.session.get(PoolTimerSession, s8_id)
        free1 = sess.effective_free_seconds(end)
        charge1 = ticket_ops_svc._charge(sess, end)['charge_cents']
        expect = billing.calculate_charge(start, end, 'PER_MINUTE', 6000, free0 + 1800)['charge_cents']
        check('3.8 POOL 30 min: free seconds +1800', free1 == free0 + 1800, f'{free0} -> {free1}')
        check('3.8 POOL 30 min: charge equals the charge with 30 extra free minutes',
              charge1 == expect and charge1 < charge0, f'{charge0} -> {charge1} (expect {expect})')
        check('3.8 POOL reward has discount 0 and pool_seconds_for_ticket = 1800',
              reds(t8_id)[0].discount_cents == 0
              and loyalty_svc.pool_seconds_for_ticket(tk(t8_id)) == 1800)
        sess = db.session.get(PoolTimerSession, s8_id)
        sess.end_time, sess.status = datetime.now(timezone.utc), 'COMPLETED'
        s8b = PoolTimerSession(ticket_id=t8_id, resource_id=POOL_RES2,
                               start_time=start + timedelta(minutes=95), status='ACTIVE',
                               billing_mode='PER_MINUTE', rate_cents=6000)
        db.session.add(s8b)
        db.session.commit()
        s8b_id = s8b.id
        db.session.expire_all()
        later = db.session.get(PoolTimerSession, s8b_id)
        check('3.8 the grant is once per ticket: a later session gets none',
              later.effective_free_seconds(end + timedelta(minutes=60)) == 0
              and db.session.get(PoolTimerSession, s8_id).effective_free_seconds(end) == free0 + 1800)
        # (SIN_MESA on an EXPRESS ticket is checked in 3.3)

        # ── 3.8b reward between sessions: the running one gets the minutes ──
        t8c_id = new_ticket('TABLE', resource_id=POOL_RES3).id
        now = datetime.now(timezone.utc)
        sa_start, sa_end = now - timedelta(hours=3), now - timedelta(hours=2)
        sa_charge = billing.calculate_charge(sa_start, sa_end, 'PER_MINUTE', 6000, 0)['charge_cents']
        sa = PoolTimerSession(ticket_id=t8c_id, resource_id=POOL_RES3, start_time=sa_start,
                              end_time=sa_end, status='COMPLETED', billing_mode='PER_MINUTE',
                              rate_cents=6000, charge_cents=sa_charge, duration_seconds=3600)
        sb_start = now - timedelta(minutes=60)
        sb = PoolTimerSession(ticket_id=t8c_id, resource_id=POOL_RES3, start_time=sb_start,
                              status='ACTIVE', billing_mode='PER_MINUTE', rate_cents=6000)
        db.session.add_all([sa, sb])
        db.session.commit()
        sa_id, sb_id = sa.id, sb.id
        sb_end = sb_start + timedelta(minutes=60)
        sb_charge0 = ticket_ops_svc._charge(db.session.get(PoolTimerSession, sb_id), sb_end)['charge_cents']
        fe.add('818181', R_POOL, '30 min de billar')
        apply(t8c_id, '818181')
        db.session.expire_all()
        sa, sb = db.session.get(PoolTimerSession, sa_id), db.session.get(PoolTimerSession, sb_id)
        sb_charge1 = ticket_ops_svc._charge(sb, sb_end)['charge_cents']
        check('3.8b finished session unchanged: no reward seconds, same charge',
              sa.effective_free_seconds() == 0 and ticket_ops_svc._charge(sa, sa_end)['charge_cents'] == sa_charge
              and sa.charge_cents == sa_charge, f'{sa.effective_free_seconds()}')
        check('3.8b running session: charge drops by 30 minutes',
              sb.effective_free_seconds(sb_end) == 1800
              and sb_charge1 == billing.calculate_charge(sb_start, sb_end, 'PER_MINUTE', 6000, 1800)['charge_cents']
              and sb_charge1 < sb_charge0, f'{sb_charge0} -> {sb_charge1}')
        # Stop the running session, start another: the minutes stay where they were.
        sb.end_time, sb.status = datetime.now(timezone.utc), 'COMPLETED'
        sc = PoolTimerSession(ticket_id=t8c_id, resource_id=POOL_RES3,
                              start_time=datetime.now(timezone.utc), status='ACTIVE',
                              billing_mode='PER_MINUTE', rate_cents=6000)
        db.session.add(sc)
        db.session.commit()
        sc_id = sc.id
        db.session.expire_all()
        frees = [db.session.get(PoolTimerSession, i).effective_free_seconds() for i in (sa_id, sb_id, sc_id)]
        check('3.8b never on two sessions: a later session gets none, the stopped one keeps them',
              frees == [0, 1800, 0], f'{frees}')
        db.session.execute(text("UPDATE ticket_loyalty_redemptions SET status = 'REVIEW' WHERE ticket_id = :t"),
                           {'t': t8c_id})
        db.session.commit()
        db.session.expire_all()
        check('3.8b a POOL reward under REVIEW still counts (pool_seconds_for_ticket, its session)',
              loyalty_svc.pool_seconds_for_ticket(tk(t8c_id)) == 1800
              and db.session.get(PoolTimerSession, sb_id).effective_free_seconds() == 1800)

        # ── 3.9 editing the link after apply changes nothing ────────────────
        loyalty_svc.save_link(R_BEER, '1 cerveza gratis', 'PRODUCT', pct=50, item_ids=[BEER])
        db.session.commit()
        t = tk(t2_id)
        t.recalculate_totals()
        db.session.commit()
        rr = reds(t2_id)
        check('3.9 link edited to 50%: applied redemption keeps 100%',
              rr[0].pct == 100 and rr[0].discount_cents == 6000 and tk(t2_id).total_cents == 2500,
              f'{rr[0].pct} {rr[0].discount_cents}')
        loyalty_svc.save_link(R_BEER, '1 cerveza gratis', 'PRODUCT', pct=100, item_ids=[BEER])
        db.session.commit()

        # ── 3.10 offline apply ──────────────────────────────────────────────
        set_setting('loyalty.rewards_cache', json.dumps([
            {'id': R_BEER, 'titulo': '1 cerveza gratis', 'activa': True},
            {'id': R_BILL, 'titulo': '10% de la cuenta', 'activa': True},
        ]))
        t10_id = new_ticket().id
        add(t10_id, BEER)
        fe.down = True
        ok, det, e = refusal('FRECUENTEASY_NO_RESPONDE', t10_id, '101010')
        offl = {o['reward_id'] for o in (getattr(e, 'extra', None) or {}).get('offline_rewards', [])}
        check('3.10 down: offline_rewards = links that the saved copy still lists',
              ok and offl == {R_BEER, R_BILL}, f'{det} {offl}')
        n_ap = len(fe.aplicados())
        red10 = loyalty_svc.apply_offline(tk(t10_id), '101010', R_BEER, mgr.id)
        db.session.commit()
        red10_id = red10.id
        rr = reds(t10_id)
        check('3.10 offline: UNCONFIRMED, no canje id, discount applied',
              len(rr) == 1 and rr[0].status == 'UNCONFIRMED' and rr[0].canje_id is None
              and rr[0].discount_cents == 6000 and tk(t10_id).total_cents == 0,
              f'{[(x.status, x.discount_cents) for x in rr]}')
        check('3.10 offline: outbox row "confirm"',
              [o.action for o in LoyaltyOutbox.query.filter_by(redemption_id=red10_id).all()] == ['confirm'])
        check('3.10 offline: audit LOYALTY_APPLIED_OFFLINE and no aplicar call',
              AuditLog.query.filter_by(action='LOYALTY_APPLIED_OFFLINE', entity_id=t10_id).count() == 1
              and len(fe.aplicados()) == n_ap)
        t10b_id = new_ticket().id
        add(t10b_id, BEER)
        try:
            loyalty_svc.apply_offline(tk(t10b_id), '101010', R_BEER, mgr.id)
            db.session.commit()
            check('3.10 the same PIN offline on a second ticket is refused', False, 'no refusal')
        except LoyaltyRefusal as e:
            db.session.rollback()
            check('3.10 the same PIN offline on a second ticket is refused', e.code == 'YA_APLICADO', e.code)
        try:
            loyalty_svc.apply_offline(tk(t10b_id), '101011', R_POOL, mgr.id)
            db.session.commit()
            check('3.10 a reward not in the saved copy is refused offline', False, 'no refusal')
        except LoyaltyRefusal as e:
            db.session.rollback()
            check('3.10 a reward not in the saved copy is refused offline', True, e.code)
        try:
            loyalty_svc.apply_offline(tk(t10b_id), '101012', R_BEER, waiter.id)
            db.session.commit()
            check('3.10 a waiter cannot apply offline', False, 'no refusal')
        except LoyaltyRefusal as e:
            db.session.rollback()
            check('3.10 a waiter cannot apply offline', e.code == 'FORBIDDEN', e.code)
        fe.down = False
        # frequenteasy is back: the PIN applied offline is still pendiente there.
        fe.add('101010', R_BEER, '1 cerveza gratis')
        ok, det, _ = refusal('YA_APLICADO', t10b_id, '101010', MSG['YA_APLICADO'])
        check('3.10 a PIN applied offline is refused online on another ticket (no aplicar)', ok, det)
        ok, det, _ = refusal('YA_APLICADO', t10_id, '101010', MSG['YA_APLICADO'])
        check('3.10 ... and online on the same ticket (no aplicar)', ok, det)
        check('3.10 still one discount for that PIN',
              TicketLoyaltyRedemption.query.filter_by(pin='101010').count() == 1
              and tk(t10b_id).discount_cents == 0)
        # The confirmation failed: the offline row goes to REVIEW (canje_id NULL)
        # and still counts, so the PIN stays blocked online.
        db.session.execute(text("UPDATE ticket_loyalty_redemptions SET status = 'REVIEW'"
                                " WHERE pin = '101010' AND canje_id IS NULL"))
        db.session.commit()
        ok, det, _ = refusal('YA_APLICADO', t10b_id, '101010', MSG['YA_APLICADO'])
        check('3.10 an offline reward under REVIEW (no canje id) blocks the PIN online (no aplicar)',
              ok and TicketLoyaltyRedemption.query.filter_by(pin='101010').count() == 1, det)

        # ── 3.11 to_dict ────────────────────────────────────────────────────
        set_setting('loyalty.api_key', 'SECRET-KEY-T3-XYZ')
        d = tk(t2_id).to_dict()
        lr = d.get('loyalty_redemptions') or []
        blob = json.dumps(d, default=str)
        check('3.11 to_dict lists the redemption with name, title, status, discount',
              len(lr) == 1 and lr[0].get('customer_name') == 'María López'
              and lr[0].get('reward_title') == '1 cerveza gratis' and lr[0].get('status') == 'LINKED'
              and lr[0].get('discount_cents') == 6000, f'{lr}')
        check('3.11 pin_hint shows only the last 2 digits',
              bool(lr) and str(lr[0].get('pin_hint', '')).endswith('22') and '222222' not in blob
              and 'pin' not in lr[0], f"{lr[0].get('pin_hint') if lr else None}")
        check('3.11 no API key in the ticket payload',
              'SECRET-KEY-T3-XYZ' not in blob and 'api_key' not in blob)
        check('3.11 a ticket without rewards has an empty list',
              tk(t1_id).to_dict().get('loyalty_redemptions') == [])

        # ── 3.12 no redemptions ⇒ totals exactly as before ──────────────────
        t12_id = new_ticket().id
        add(t12_id, CKT)
        add(t12_id, FOOD)
        t = tk(t12_id)
        t.manual_discount_pct = 15
        t.recalculate_totals()
        db.session.commit()
        t = tk(t12_id)
        check('3.12 no redemptions: manual % on the full subtotal as before',
              t.discount_cents == round(82500 * 15 / 100)
              and t.total_cents == 82500 - round(82500 * 15 / 100),
              f'{t.discount_cents} {t.total_cents}')

        # ── 3.13 the manager picks the unit; a voided target falls back ─────
        t13_id = new_ticket().id
        line_a = add(t13_id, BEER)
        line_b = add(t13_id, BEER)
        line_c = add(t13_id, CKT)
        fe.add('131313', R_BEER, '1 cerveza gratis')
        red13 = apply(t13_id, '131313')
        red13_id = red13.id
        check('3.13 default target is the first beer added', reds(t13_id)[0].target_line_item_id == line_a)
        loyalty_svc.choose_target(db.session.get(TicketLoyaltyRedemption, red13_id), line_b)
        db.session.commit()
        t = tk(t13_id)
        t.recalculate_totals()
        db.session.commit()
        rr = reds(t13_id)
        check('3.13 choose_target moves it to the second beer and it stays there',
              rr[0].target_line_item_id == line_b and rr[0].discount_cents == 6000
              and tk(t13_id).discount_cents == 6000, f'{rr[0].target_line_item_id}')
        try:
            loyalty_svc.choose_target(db.session.get(TicketLoyaltyRedemption, red13_id), line_c)
            db.session.commit()
            check('3.13 choose_target on a cocktail is refused', False, 'no refusal')
        except LoyaltyRefusal as e:
            db.session.rollback()
            check('3.13 choose_target on a cocktail is refused', e.code == 'LINEA_INVALIDA', e.code)
        db.session.execute(text("UPDATE ticket_line_items SET status = 'VOIDED' WHERE id = :i"),
                           {'i': line_b})
        db.session.commit()
        t = tk(t13_id)
        t.recalculate_totals()
        db.session.commit()
        rr = reds(t13_id)
        check('3.13 voiding the target moves the reward to the other beer',
              rr[0].target_line_item_id == line_a and rr[0].discount_cents == 6000)
        db.session.execute(text("UPDATE ticket_line_items SET status = 'VOIDED' WHERE id = :i"),
                           {'i': line_a})
        db.session.commit()
        t = tk(t13_id)
        t.recalculate_totals()
        db.session.commit()
        rr = reds(t13_id)
        d = tk(t13_id).to_dict()['loyalty_redemptions'][0]
        check('3.13 no beer left: reward waits for an item, discount 0',
              rr[0].target_line_item_id is None and rr[0].discount_cents == 0
              and tk(t13_id).total_cents == 2500 and d['waiting_for_item'] is True)
        check('3.13 a waiting reward names the product it needs',
              d.get('products') == f'ZZ {t3} Cerveza', d.get('products'))

        # ── 3.14 money rules ────────────────────────────────────────────────
        def line_promo(tid, line_id, cents):
            db.session.add(LineItemPromotion(line_item_id=line_id, ticket_id=tid,
                                             promotion_id=HH, discount_cents=cents))
            db.session.commit()
            t = tk(tid)
            t.recalculate_totals()
            db.session.commit()

        def discounts(tid):
            return [x.discount_cents for x in reds(tid)]

        # PRODUCT on a line that already has a promotion: never below 0.
        ta = new_ticket().id
        la = add(ta, BEER)
        line_promo(ta, la, 3000)
        fe.add('140001', R_BEER, '1 cerveza gratis')
        apply(ta, '140001')
        t = tk(ta)
        check('3.14 beer 6000 with 50% happy hour + 100% reward -> reward 3000, line 0, total 0',
              discounts(ta) == [3000] and t.discount_cents == 6000 and t.total_cents == 0,
              f'{discounts(ta)} {t.discount_cents} {t.total_cents}')

        # BILL and PRODUCT on one ticket.
        tb = new_ticket().id
        add(tb, FOOD)
        add(tb, BEER)
        fe.add('140002', R_BEER, '1 cerveza gratis')
        fe.add('140003', R_BILL, '10% de la cuenta')
        apply(tb, '140002')
        apply(tb, '140003')
        t = tk(tb)
        check('3.14 food 80000 + beer 6000, beer reward + BILL 10% cap 5000 -> 6000 + 5000',
              discounts(tb) == [6000, 5000] and t.discount_cents == 11000 and t.total_cents == 75000,
              f'{discounts(tb)} {t.discount_cents} {t.total_cents}')

        # BILL amount.
        tc = new_ticket().id
        add(tc, FOOD)
        fe.add('140004', R_BAMT, '$30 de la cuenta')
        apply(tc, '140004')
        check('3.14 BILL amount $30 on $800 -> 3000', discounts(tc) == [3000]
              and tk(tc).total_cents == 77000, f'{discounts(tc)} {tk(tc).total_cents}')

        # BILL amount after a PRODUCT reward that already took everything.
        td = new_ticket().id
        add(td, BEER)
        fe.add('140005', R_BEER, '1 cerveza gratis')
        fe.add('140006', R_BAMT, '$30 de la cuenta')
        apply(td, '140005')
        apply(td, '140006')
        t = tk(td)
        check('3.14 rewards never take more than food and drinks (beer 6000: 6000 + 0)',
              discounts(td) == [6000, 0] and t.discount_cents == 6000 and t.total_cents == 0,
              f'{discounts(td)} {t.discount_cents}')

        # BILL percentage with no cap.
        te = new_ticket().id
        add(te, FOOD)
        fe.add('140007', R_BPCT, '10% sin tope')
        apply(te, '140007')
        check('3.14 BILL 10% with no cap on $800 -> 8000', discounts(te) == [8000]
              and tk(te).total_cents == 72000, f'{discounts(te)}')

        # BILL with a line promotion in its base.
        tf = new_ticket().id
        lf = add(tf, FOOD)
        line_promo(tf, lf, 10000)
        fe.add('140008', R_BPCT, '10% sin tope')
        apply(tf, '140008')
        t = tk(tf)
        check('3.14 BILL 10% on 80000 - 10000 promotion -> 7000',
              discounts(tf) == [7000] and t.discount_cents == 17000 and t.total_cents == 63000,
              f'{discounts(tf)} {t.discount_cents} {t.total_cents}')

        # Frozen statuses: CONSUMED and REVIEW keep discount + target and hold their unit.
        tg = new_ticket().id
        lg1 = add(tg, BEER)
        fe.add('140009', R_BEER, '1 cerveza gratis')
        g1 = apply(tg, '140009').id
        db.session.execute(text("UPDATE ticket_loyalty_redemptions SET status = 'CONSUMED' WHERE id = :i"),
                           {'i': g1})
        db.session.commit()
        fe.add('140010', R_BEER, '1 cerveza gratis')
        g2 = apply(tg, '140010').id
        check('3.14 a CONSUMED reward holds its unit: a new reward gets nothing',
              discounts(tg) == [6000, 0], f'{discounts(tg)}')
        lg2 = add(tg, BEER)
        db.session.execute(text("UPDATE ticket_loyalty_redemptions SET status = 'REVIEW' WHERE id = :i"),
                           {'i': g2})
        db.session.commit()
        fe.add('140011', R_BEER, '1 cerveza gratis')
        apply(tg, '140011')
        check('3.14 a REVIEW reward holds its unit too',
              discounts(tg) == [6000, 6000, 0], f'{discounts(tg)}')
        db.session.execute(text("UPDATE ticket_line_items SET status = 'VOIDED' WHERE id = ANY(:i)"),
                           {'i': [lg1, lg2]})
        db.session.commit()
        t = tk(tg)
        t.recalculate_totals()
        db.session.commit()
        rr = reds(tg)
        t = tk(tg)
        check('3.14 after voiding the items: CONSUMED and REVIEW keep discount and target',
              [(x.status, x.discount_cents, x.target_line_item_id) for x in rr[:2]]
              == [('CONSUMED', 6000, lg1), ('REVIEW', 6000, lg2)]
              and rr[2].discount_cents == 0 and rr[2].target_line_item_id is None,
              f'{[(x.status, x.discount_cents) for x in rr]}')
        check('3.14 REVIEW and CONSUMED count in the ticket discount', t.discount_cents == 12000,
              f'{t.discount_cents}')

        # eligible_line_ids: only the lines the reward could target.
        te = new_ticket().id
        le_beer = add(te, BEER)
        le_food = add(te, FOOD)
        fe.add('150001', R_BEER, '1 cerveza gratis')
        ge = apply(te, '150001').id
        d_e = [x for x in tk(te).to_dict()['loyalty_redemptions'] if x['id'] == ge][0]
        check('3.15 eligible_line_ids lists only the beer line',
              d_e['eligible_line_ids'] == [le_beer] and le_food not in d_e['eligible_line_ids'],
              f"{d_e['eligible_line_ids']}")
        db.session.execute(text("UPDATE ticket_loyalty_redemptions SET status = 'CONSUMED' WHERE id = :i"),
                           {'i': ge})
        db.session.commit()
        d_e = [x for x in tk(te).to_dict()['loyalty_redemptions'] if x['id'] == ge][0]
        check('3.15 eligible_line_ids is empty once CONSUMED', d_e['eligible_line_ids'] == [],
              f"{d_e['eligible_line_ids']}")
    finally:
        loyalty_client.client_from_settings = _orig_client
        db.session.rollback()
        db.session.execute(text(
            "DELETE FROM loyalty_outbox WHERE redemption_id IN (SELECT id FROM ticket_loyalty_redemptions"
            " WHERE ticket_id = ANY(:t))"), {'t': ticket_ids})
        db.session.execute(text("DELETE FROM ticket_loyalty_redemptions WHERE ticket_id = ANY(:t)"),
                           {'t': ticket_ids})
        db.session.execute(text("DELETE FROM loyalty_reward_links WHERE reward_id LIKE :p"), {'p': f'{t3}-%'})
        db.session.execute(text("DELETE FROM settings WHERE key LIKE 'loyalty.%'"))
        # Keep the tickets (they carry stock movements) but take them off the floor.
        db.session.execute(text("UPDATE pool_timer_sessions SET status = 'COMPLETED', end_time = now()"
                                " WHERE ticket_id = ANY(:t) AND end_time IS NULL"), {'t': ticket_ids})
        db.session.execute(text("UPDATE tickets SET status = 'VOID' WHERE id = ANY(:t)"), {'t': ticket_ids})
        db.session.execute(text("UPDATE menu_items SET is_active = false WHERE id = ANY(:m)"), {'m': menu_ids})
        db.session.execute(text("UPDATE resources SET is_active = false WHERE id = ANY(:r)"), {'r': res_ids})
        db.session.commit()

# ═════ Section 4 (Task 4): close/cancel hooks, outbox, scheduler job ══════════
# frequenteasy is the real in-memory fake (app.dev.fake_frequenteasy) on
# 127.0.0.1; the POS reaches it through loyalty.base_url / loyalty.api_key.
import logging  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

import requests  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app.dev import fake_frequenteasy  # noqa: E402

logging.getLogger('werkzeug').setLevel(logging.ERROR)
KEY4 = 'sk_test_T4_SECRET'
fake = fake_frequenteasy.create_app(KEY4)
server4 = make_server('127.0.0.1', 0, fake, threaded=True)
BASE4 = f'http://127.0.0.1:{server4.server_port}'
threading.Thread(target=server4.serve_forever, daemon=True).start()
WARN = 'La recompensa de {} no se usó: se regresó al cliente.'
MGR_PIN = os.environ.get('MANAGER_PIN', '5678')

with app.app_context():
    adm = User.query.filter_by(role='ADMIN', is_active=True).first()
    mgr = User.query.filter_by(role='MANAGER', is_active=True).first()
    HA = {'Authorization': 'Bearer ' + create_access_token(
        identity=adm.id, additional_claims={'role': 'ADMIN', 'name': adm.name})}
    t4 = f'T4-{uuid.uuid4().hex[:6]}'
    ids4, menu4, res4 = [], [], []
    moved_session = None
    _orig_client4 = loyalty_client.client_from_settings

    def set4(key, value):
        row = db.session.get(Setting, key)
        if row is None:
            db.session.add(Setting(key=key, value=value))
        else:
            row.value = value
        db.session.commit()

    def tk4(tid):
        db.session.expire_all()
        return db.session.get(Ticket, tid)

    def reds4(tid):
        db.session.expire_all()
        return (TicketLoyaltyRedemption.query.filter_by(ticket_id=tid)
                .order_by(TicketLoyaltyRedemption.created_at).all())

    def ob(red_id):
        db.session.expire_all()
        return LoyaltyOutbox.query.filter_by(redemption_id=red_id).order_by(LoyaltyOutbox.id).all()

    def new4(ttype='EXPRESS', resource_id=None):
        t = Ticket(resource_id=resource_id, status='OPEN', opened_by=adm.id, ticket_type=ttype)
        db.session.add(t)
        db.session.commit()
        ids4.append(t.id)
        return t.id

    def add4(tid, menu_id):
        r = client.post(f'{API}/tickets/{tid}/items', headers=HA,
                        json={'menu_item_id': menu_id, 'quantity': 1})
        if r.status_code not in (200, 201):
            raise RuntimeError(f'add_item {r.status_code} {r.get_json()}')
        return r.get_json()['id']

    def apply4(tid, pin):
        red = loyalty_svc.apply_pin(tk4(tid), pin, mgr.id)
        db.session.commit()
        return red.id

    def offline4(tid, pin, reward_id):
        red = loyalty_svc.apply_offline(tk4(tid), pin, reward_id, mgr.id)
        db.session.commit()
        return red.id

    def close4(tid):
        return client.post(f'{API}/tickets/{tid}/close', headers=HA, json={'payment_type': 'CASH'})

    def void4(tid, line_id):
        return client.delete(f'{API}/tickets/{tid}/items/{line_id}', headers=HA,
                             json={'reason': 'Error de captura', 'pin': MGR_PIN,
                                   'disposition': 'RETURNED'})

    def run4(now=None):
        out = loyalty_svc.process_outbox(now=now)
        db.session.expire_all()
        return out

    def red4(rid):
        db.session.expire_all()
        return db.session.get(TicketLoyaltyRedemption, rid)

    def audits(action, rid):
        return [a for a in AuditLog.query.filter_by(action=action).all()
                if (a.after_state or {}).get('redemption_id') == rid]

    def session4(tid, res_id, start, end=None):
        s = PoolTimerSession(ticket_id=tid, resource_id=res_id, start_time=start, end_time=end,
                             status='COMPLETED' if end else 'ACTIVE', billing_mode='PER_MINUTE',
                             rate_cents=6000)
        if end is not None:
            s.charge_cents = billing.calculate_charge(start, end, 'PER_MINUTE', 6000, 0)['charge_cents']
            s.duration_seconds = int((end - start).total_seconds())
        db.session.add(s)
        db.session.commit()
        return s.id

    try:
        set4('loyalty.enabled', 'true')
        set4('loyalty.base_url', BASE4)
        set4('loyalty.api_key', KEY4)
        cat4 = MenuCategory(name=f'{t4} Cervezas', routing='BAR')
        db.session.add(cat4)
        db.session.flush()
        beer4 = MenuItem(category_id=cat4.id, name=f'ZZ {t4} Cerveza', price_cents=6000)
        snack4 = MenuItem(category_id=cat4.id, name=f'ZZ {t4} Papas', price_cents=4000)
        db.session.add_all([beer4, snack4])
        db.session.flush()
        BEER4, SNACK4 = beer4.id, snack4.id
        menu4 += [BEER4, SNACK4]
        tables = [Resource(code=f'L4{uuid.uuid4().hex[:5]}', name=f'{t4} Mesa {i}', type='POOL_TABLE',
                           status='IN_USE') for i in range(7)]
        db.session.add_all(tables)
        if not db.session.execute(text("SELECT 1 FROM cash_sessions WHERE status = 'OPEN'")).scalar():
            db.session.execute(text(
                "INSERT INTO cash_sessions (id, date, status, opening_fund_cents, opened_by, opened_at)"
                " VALUES (gen_random_uuid()::text, CURRENT_DATE, 'OPEN', 0, :u, now())"), {'u': adm.id})
        db.session.commit()
        TBL = [r.id for r in tables]
        res4 += TBL
        RB, RP, RL = f'{t4}-beer', f'{t4}-pool', f'{t4}-bill'
        loyalty_svc.save_link(RB, '1 cerveza gratis', 'PRODUCT', pct=100, item_ids=[BEER4])
        loyalty_svc.save_link(RP, '30 min de billar', 'POOL', free_minutes=30)
        loyalty_svc.save_link(RL, '10% de la cuenta', 'BILL', pct=10)
        db.session.commit()
        fake.add_reward(RB, '1 cerveza gratis')
        fake.add_reward(RP, '30 min de billar')
        fake.add_reward(RL, '10% de la cuenta')
        set4('loyalty.rewards_cache', json.dumps([
            {'id': RB, 'titulo': '1 cerveza gratis', 'activa': True},
            {'id': RP, 'titulo': '30 min de billar', 'activa': True},
            {'id': RL, 'titulo': '10% de la cuenta', 'activa': True}]))

        # ── 4.1 close with a used PRODUCT reward ⇒ CONSUMED, consume sent ───
        a_id = new4()
        add4(a_id, BEER4)
        c41 = fake.add_canje('410001', RB, 'María López')
        r41 = apply4(a_id, '410001')
        r = close4(a_id)
        j = r.get_json() or {}
        red = red4(r41)
        check('4.1 close -> 200 with an empty loyalty_warnings list',
              r.status_code == 200 and j.get('loyalty_warnings') == [],
              f'{r.status_code} {j.get("loyalty_warnings")}')
        check('4.1 redemption CONSUMED with closed_at and its discount',
              red.status == 'CONSUMED' and red.closed_at is not None and red.discount_cents == 6000,
              f'{red.status} {red.discount_cents}')
        check('4.1 ticket closed with the reward discount', tk4(a_id).status == 'CLOSED'
              and tk4(a_id).total_cents == 0, f'{tk4(a_id).total_cents}')
        rows = ob(r41)
        check('4.1 one pending outbox row "consume"',
              [(o.action, o.done_at) for o in rows] == [('consume', None)],
              f'{[(o.action, o.done_at) for o in rows]}')
        check('4.1 the close itself did not call frequenteasy', fake.state(c41) == 'aplicado')
        check('4.1 audit LOYALTY_CONSUMED', len(audits('LOYALTY_CONSUMED', r41)) == 1)
        out = run4()
        check('4.1 process_outbox -> fake consumido, row done',
              fake.state(c41) == 'consumido' and ob(r41)[0].done_at is not None, f'{out}')

        # ── 4.2 frequenteasy down during close ──────────────────────────────
        b_id = new4()
        add4(b_id, BEER4)
        c42 = fake.add_canje('420001', RB, 'Juan Pérez')
        r42 = apply4(b_id, '420001')
        fake.fail_mode = 'down'
        t0 = time.monotonic()
        r = close4(b_id)
        dt = time.monotonic() - t0
        check('4.2 close with frequenteasy down -> 200 in < 1 s', r.status_code == 200 and dt < 1.0,
              f'{r.status_code} {dt:.2f}s')
        rows = ob(r42)
        check('4.2 consume row pending, 0 attempts',
              len(rows) == 1 and rows[0].action == 'consume' and rows[0].done_at is None
              and rows[0].attempts == 0)
        now = datetime.now(timezone.utc)
        out = run4(now)
        row = ob(r42)[0]
        check('4.2 down: attempts 1, retry in 2 min, error kept, not done',
              row.attempts == 1 and row.done_at is None and bool(row.last_error)
              and abs((row.next_attempt_at - now).total_seconds() - 120) < 2,
              f'{out} {row.attempts} {row.next_attempt_at}')
        out = run4(now + timedelta(minutes=1))
        check('4.2 not retried before its time', ob(r42)[0].attempts == 1, f'{out}')
        later = now + timedelta(minutes=3)
        run4(later)
        row = ob(r42)[0]
        check('4.2 second failure: attempts 2, retry in 4 min',
              row.attempts == 2 and abs((row.next_attempt_at - later).total_seconds() - 240) < 2,
              f'{row.attempts} {row.next_attempt_at}')
        check('4.2 the redemption stays CONSUMED while frequenteasy is down',
              red4(r42).status == 'CONSUMED' and fake.state(c42) == 'aplicado')
        check('4.2 backoff: min(2**attempts, 60) minutes',
              [loyalty_svc.retry_minutes(n) for n in (1, 2, 5, 6, 7, 20)] == [2, 4, 32, 60, 60, 60])
        fake.fail_mode = None
        run4(now + timedelta(hours=2))
        row = ob(r42)[0]
        check('4.2 after recovery -> consumido, row done', fake.state(c42) == 'consumido'
              and row.done_at is not None, f'{fake.state(c42)}')

        # ── 4.3 close with an unused reward ⇒ RELEASED, warning, pendiente ──
        c_id = new4()
        add4(c_id, SNACK4)
        c43 = fake.add_canje('430001', RB, 'Ana Ruiz')
        r43 = apply4(c_id, '430001')
        r = close4(c_id)
        j = r.get_json() or {}
        red = red4(r43)
        check('4.3 close -> 200 with the exact warning',
              r.status_code == 200 and j.get('loyalty_warnings') == [WARN.format('Ana Ruiz')],
              f'{j.get("loyalty_warnings")}')
        check('4.3 redemption RELEASED, no discount', red.status == 'RELEASED' and red.discount_cents == 0
              and tk4(c_id).total_cents == 4000, f'{red.status}')
        check('4.3 one release row queued', [o.action for o in ob(r43)] == ['release'])
        rel = audits('LOYALTY_RELEASED', r43)
        check('4.3 audit LOYALTY_RELEASED reason close-unused',
              len(rel) == 1 and (rel[0].after_state or {}).get('reason') == 'close-unused',
              f'{[(a.after_state or {}).get("reason") for a in rel]}')
        run4()
        check('4.3 process_outbox -> fake pendiente again', fake.state(c43) == 'pendiente'
              and ob(r43)[0].done_at is not None)

        # POOL used: saved = charge without the reward's 30 min − charge with them.
        p_id = new4('TABLE', TBL[0])
        start = datetime.now(timezone.utc) - timedelta(minutes=90)
        s_id = session4(p_id, TBL[0], start)
        c43p = fake.add_canje('430002', RP, 'Luis Mora')
        r43p = apply4(p_id, '430002')
        r = close4(p_id)
        db.session.expire_all()
        sess = db.session.get(PoolTimerSession, s_id)
        free = sess.effective_free_seconds(sess.end_time)
        with_r = billing.calculate_charge(sess.start_time, sess.end_time, 'PER_MINUTE', 6000,
                                          free)['charge_cents']
        without = billing.calculate_charge(sess.start_time, sess.end_time, 'PER_MINUTE', 6000,
                                           free - 1800)['charge_cents']
        red = red4(r43p)
        check('4.3 POOL used: CONSUMED, pool_saved_cents = charge without − charge with',
              r.status_code == 200 and red.status == 'CONSUMED' and red.pool_saved_cents == without - with_r
              and red.pool_saved_cents > 0 and sess.charge_cents == with_r,
              f'{red.status} {red.pool_saved_cents} vs {without - with_r}; charge {sess.charge_cents}')
        check('4.3 POOL used: consume row, no warning',
              [o.action for o in ob(r43p)] == ['consume'] and (r.get_json() or {}).get('loyalty_warnings') == [])

        # POOL that saved nothing (applied after its only session ended) ⇒ given back.
        q_id = new4('TABLE', TBL[1])
        now = datetime.now(timezone.utc)
        session4(q_id, TBL[1], now - timedelta(minutes=120), now - timedelta(minutes=60))
        c43q = fake.add_canje('430003', RP, 'Rosa Gil')
        r43q = apply4(q_id, '430003')
        r = close4(q_id)
        red = red4(r43q)
        check('4.3 POOL saved nothing: RELEASED with warning, pool_saved_cents 0, charge unchanged',
              r.status_code == 200 and red.status == 'RELEASED' and red.pool_saved_cents == 0
              and (r.get_json() or {}).get('loyalty_warnings') == [WARN.format('Rosa Gil')]
              and tk4(q_id).pool_time_cents == 6000,
              f'{red.status} {red.pool_saved_cents} {tk4(q_id).pool_time_cents}')
        run4()
        check('4.3 POOL: saved-nothing one pendiente, used one consumido',
              fake.state(c43q) == 'pendiente' and fake.state(c43p) == 'consumido')

        # ── 4.4 cancel / force-close / clean-ghosts / void-timer ⇒ release ──
        def released(rid, reason):
            red = red4(rid)
            rows = ob(rid)
            rel = audits('LOYALTY_RELEASED', rid)
            return (red.status == 'RELEASED' and [o.action for o in rows] == ['release']
                    and len(rel) == 1 and (rel[0].after_state or {}).get('reason') == reason), \
                f'{red.status} {[o.action for o in rows]} {[(a.after_state or {}).get("reason") for a in rel]}'

        d_id = new4()
        c44a = fake.add_canje('440001', RL, 'Caro Vega')
        r44a = apply4(d_id, '440001')
        r = client.post(f'{API}/tickets/{d_id}/cancel', headers=HA)
        ok, det = released(r44a, 'cancel')
        check('4.4 cancel -> RELEASED + release row', r.status_code == 200 and ok, f'{r.status_code} {det}')

        e_id = new4()
        add4(e_id, BEER4)
        c44b = fake.add_canje('440002', RB, 'Beto Sol')
        r44b = apply4(e_id, '440002')
        r = client.post(f'{API}/tickets/{e_id}/force-close', headers=HA, json={'reason': 'cuenta atorada'})
        ok, det = released(r44b, 'force-close')
        check('4.4 force-close -> RELEASED + release row', r.status_code == 200 and ok, f'{r.status_code} {det}')
        check('4.4 force-close: the given-back reward no longer discounts the ticket',
              tk4(e_id).status == 'CLOSED' and tk4(e_id).discount_cents == 0
              and tk4(e_id).total_cents == 6000, f'{tk4(e_id).discount_cents}')

        db.session.get(Resource, TBL[2]).status = 'AVAILABLE'
        db.session.commit()
        f_id = new4('TABLE', TBL[2])
        c44c = fake.add_canje('440003', RL, 'Dani Paz')
        r44c = apply4(f_id, '440003')
        r = client.post(f'{API}/tickets/clean-ghosts', headers=HA, json={})
        ok, det = released(r44c, 'clean-ghosts')
        check('4.4 clean-ghosts -> RELEASED + release row',
              r.status_code == 200 and f_id in ((r.get_json() or {}).get('ticket_ids') or []) and ok, det)

        g_id = new4('TABLE', TBL[3])
        session4(g_id, TBL[3], datetime.now(timezone.utc) - timedelta(minutes=10))
        c44d = fake.add_canje('440004', RP, 'Eva Rey')
        r44d = apply4(g_id, '440004')
        r = client.post(f'{API}/tickets/{g_id}/void-timer', headers=HA)
        ok, det = released(r44d, 'void-timer')
        check('4.4 void-timer that closes the ticket -> RELEASED + release row',
              r.status_code == 200 and (r.get_json() or {}).get('ticket_closed') is True and ok, det)

        h_id = new4('TABLE', TBL[4])
        add4(h_id, BEER4)
        session4(h_id, TBL[4], datetime.now(timezone.utc) - timedelta(minutes=10))
        c44e = fake.add_canje('440005', RB, 'Fer Luna')
        r44e = apply4(h_id, '440005')
        r = client.post(f'{API}/tickets/{h_id}/void-timer', headers=HA)
        check('4.4 void-timer that makes the ticket EXPRESS -> nothing released',
              r.status_code == 200 and (r.get_json() or {}).get('ticket_closed') is False
              and red4(r44e).status == 'LINKED' and ob(r44e) == [] and tk4(h_id).ticket_type == 'EXPRESS'
              and red4(r44e).discount_cents == 6000, f'{red4(r44e).status}')

        # Waiting-list entry cancelled while seated: its empty floor ticket is
        # cancelled (waiting_list._cancel_seated_ticket) and the reward goes back.
        from app.models.waiting_list import WaitingListEntry  # noqa: E402
        wl_t = new4('TABLE', TBL[6])
        wl = WaitingListEntry(party_name=f'{t4} fila', status='SEATED', floor_ticket_id=wl_t,
                              floor_resource_id=TBL[6], created_by=adm.id)
        db.session.add(wl)
        db.session.commit()
        wl_id = wl.id
        c44w = fake.add_canje('440007', RL, 'Sara Luz')
        r44w = apply4(wl_t, '440007')
        r = client.patch(f'{API}/waiting-list/{wl_id}/status', headers=HA, json={'status': 'CANCELLED'})
        ok, det = released(r44w, 'cancel')
        check('4.4 waiting-list cancel of a seated entry -> ticket CANCELLED, reward RELEASED + release row',
              r.status_code == 200 and tk4(wl_t).status == 'CANCELLED' and ok, f'{r.status_code} {det}')

        # An UNCONFIRMED reward dropped: no call, its confirm row closed.
        k_id = new4()
        fake.fail_mode = 'down'
        rk = offline4(k_id, '440006', RL)
        r = client.post(f'{API}/tickets/{k_id}/cancel', headers=HA)
        rows = ob(rk)
        check('4.4 cancel with an UNCONFIRMED reward -> RELEASED, confirm row done, no release row',
              r.status_code == 200 and red4(rk).status == 'RELEASED'
              and [(o.action, o.done_at is not None) for o in rows] == [('confirm', True)],
              f'{red4(rk).status} {[(o.action, o.done_at) for o in rows]}')
        fake.fail_mode = None
        run4()
        check('4.4 process_outbox -> all given back in frequenteasy',
              [fake.state(c) for c in (c44a, c44b, c44c, c44d, c44w)] == ['pendiente'] * 5
              and fake.state(c44e) == 'aplicado',
              f'{[fake.state(c) for c in (c44a, c44b, c44c, c44d, c44e)]}')

        # ── 4.5 move the rewarded beer away; void it ────────────────────────
        m_id = new4()
        mline = add4(m_id, BEER4)
        fake.add_canje('450001', RB, 'Gabi Ortiz')
        r45 = apply4(m_id, '450001')
        r = client.post(f'{API}/tickets/{m_id}/move-items', headers=HA,
                        json={'items': [{'id': mline, 'quantity': 1}], 'new_account_name': f'{t4} destino'})
        tgt = ((r.get_json() or {}).get('target') or {}).get('id')
        if tgt:
            ids4.append(tgt)
        red = red4(r45)
        check('4.5 move: source reward discount 0, waiting, LINKED',
              r.status_code == 200 and red.discount_cents == 0 and red.target_line_item_id is None
              and red.status == 'LINKED' and tk4(m_id).discount_cents == 0,
              f'{r.status_code} {red.discount_cents}')
        check('4.5 move: target ticket has no loyalty discount',
              tgt is not None and tk4(tgt).discount_cents == 0 and tk4(tgt).total_cents == 6000
              and reds4(tgt) == [], f'{tgt}')
        mline2 = add4(m_id, BEER4)
        check('4.5 a new beer on the source takes the reward', red4(r45).discount_cents == 6000
              and red4(r45).target_line_item_id == mline2)
        r = void4(m_id, mline2)
        red = red4(r45)
        d = tk4(m_id).to_dict()['loyalty_redemptions'][0]
        check('4.5 void the beer: discount 0, reward LINKED waiting for an item',
              r.status_code == 200 and red.discount_cents == 0 and red.status == 'LINKED'
              and d['waiting_for_item'] is True and tk4(m_id).discount_cents == 0,
              f'{r.status_code} {r.get_json()} {red.discount_cents}')
        check('4.5 no outbox row for move or void', ob(r45) == [])

        # ── 4.6 reopen + void the rewarded item ⇒ stays CONSUMED ────────────
        # Reopen refuses a ticket whose newest cash session is CLOSED; earlier
        # suite modules can leave one newer than the OPEN session. Make the
        # OPEN session the newest for this check (restored in finally).
        row = db.session.execute(text(
            "SELECT id, opened_at FROM cash_sessions WHERE status = 'OPEN'")).first()
        if row is not None:
            moved_session = (row[0], row[1])
            db.session.execute(text("UPDATE cash_sessions SET opened_at = now() WHERE id = :i"),
                               {'i': row[0]})
            db.session.commit()
        n_id = new4()
        nline = add4(n_id, BEER4)
        fake.add_canje('460001', RB, 'Hugo Paz')
        r46 = apply4(n_id, '460001')
        close4(n_id)
        run4()
        r = client.post(f'{API}/tickets/{n_id}/reopen', headers=HA, json={'reason': 'corrección'})
        check('4.6 reopen -> 200 and the reward stays CONSUMED',
              r.status_code == 200 and red4(r46).status == 'CONSUMED', f'{r.status_code} {red4(r46).status}')
        r = void4(n_id, nline)
        red = red4(r46)
        check('4.6 void the rewarded item: still CONSUMED with its discount and target',
              r.status_code == 200 and red.status == 'CONSUMED' and red.discount_cents == 6000
              and red.target_line_item_id == nline, f'{r.status_code} {red.status} {red.discount_cents}')
        check('4.6 no outbox row from reopen or void', [o.action for o in ob(r46)] == ['consume'])
        r = close4(n_id)
        check('4.6 close again: no new outbox row, no warning',
              r.status_code == 200 and [o.action for o in ob(r46)] == ['consume']
              and (r.get_json() or {}).get('loyalty_warnings') == [] and red4(r46).status == 'CONSUMED')

        # ── 4.7 offline apply, then confirmation in the background ──────────
        o_id = new4()
        add4(o_id, BEER4)
        fake.fail_mode = 'down'
        try:
            apply4(o_id, '470001')
            check('4.7 down: apply_pin refuses', False, 'no refusal')
        except LoyaltyRefusal as e:
            db.session.rollback()
            check('4.7 down: apply_pin refuses', e.code == 'FRECUENTEASY_NO_RESPONDE', e.code)
        r47 = offline4(o_id, '470001', RB)
        fake.fail_mode = None
        c47 = fake.add_canje('470001', RB, 'Iris Cano')
        run4()
        red = red4(r47)
        rows = ob(r47)
        check('4.7 confirm: LINKED with canje id, fake aplicado on this ticket',
              red.status == 'LINKED' and red.canje_id == c47 and fake.state(c47) == 'aplicado'
              and red.discount_cents == 6000, f'{red.status} {red.canje_id} {fake.state(c47)}')
        check('4.7 confirm row done', [(o.action, o.done_at is not None) for o in rows] == [('confirm', True)])

        # PIN frequenteasy does not know ⇒ REVIEW with the reason.
        o2_id = new4()
        add4(o2_id, BEER4)
        r47b = offline4(o2_id, '470002', RB)
        run4()
        red = red4(r47b)
        check('4.7 unknown PIN: REVIEW with reason PIN_NO_ENCONTRADO, discount kept',
              red.status == 'REVIEW' and 'PIN_NO_ENCONTRADO' in (red.review_reason or '')
              and red.discount_cents == 6000 and tk4(o2_id).discount_cents == 6000,
              f'{red.status} {red.review_reason}')
        rv = audits('LOYALTY_REVIEW', r47b)
        check('4.7 unknown PIN: row done + audit LOYALTY_REVIEW with the code',
              ob(r47b)[0].done_at is not None and len(rv) == 1
              and (rv[0].after_state or {}).get('code') == 'PIN_NO_ENCONTRADO',
              f'{[(a.after_state or {}) for a in rv]}')

        # The canje is a different reward ⇒ REVIEW.
        o3_id = new4()
        add4(o3_id, BEER4)
        r47c = offline4(o3_id, '470003', RB)
        c47c = fake.add_canje('470003', RP, 'Jose Rio')
        run4()
        red = red4(r47c)
        check('4.7 different reward: REVIEW, frequenteasy untouched',
              red.status == 'REVIEW' and 'RECOMPENSA_DISTINTA' in (red.review_reason or '')
              and fake.state(c47c) == 'pendiente', f'{red.status} {red.review_reason}')

        # Applied on another ticket in frequenteasy ⇒ REVIEW (YA_APLICADO).
        o4_id = new4()
        add4(o4_id, BEER4)
        r47d = offline4(o4_id, '470004', RB)
        c47d = fake.add_canje('470004', RB, 'Kim Sol')
        requests.post(f'{BASE4}/canjes/{c47d}/aplicar', json={'referenciaExterna': 'otro-pos'},
                      headers={'Authorization': f'Bearer {KEY4}'}, timeout=4)
        run4()
        red = red4(r47d)
        check('4.7 already applied elsewhere: REVIEW YA_APLICADO',
              red.status == 'REVIEW' and 'YA_APLICADO' in (red.review_reason or ''), f'{red.review_reason}')

        # Offline apply, close while down, then recovery ⇒ CONSUMED + consumido.
        o5_id = new4()
        add4(o5_id, BEER4)
        fake.fail_mode = 'down'
        r47e = offline4(o5_id, '470005', RB)
        r = close4(o5_id)
        red = red4(r47e)
        check('4.7 offline then close: CONSUMED without canje id, only the confirm row queued',
              r.status_code == 200 and red.status == 'CONSUMED' and red.canje_id is None
              and [o.action for o in ob(r47e)] == ['confirm'], f'{red.status} {[o.action for o in ob(r47e)]}')
        # Until confirmed, the same PIN cannot be applied again elsewhere.
        fake.fail_mode = None
        c47e = fake.add_canje('470005', RB, 'Lia Mar')
        o6_id = new4()
        add4(o6_id, BEER4)
        try:
            apply4(o6_id, '470005')
            check('4.7 a PIN consumed offline is refused online on another ticket', False, 'no refusal')
        except LoyaltyRefusal as e:
            db.session.rollback()
            check('4.7 a PIN consumed offline is refused online on another ticket',
                  e.code == 'YA_APLICADO' and fake.state(c47e) == 'pendiente', e.code)
        try:
            offline4(o6_id, '470005', RB)
            check('4.7 ... and offline on another ticket', False, 'no refusal')
        except LoyaltyRefusal as e:
            db.session.rollback()
            check('4.7 ... and offline on another ticket', e.code == 'YA_APLICADO', e.code)
        run4()
        red = red4(r47e)
        check('4.7 recovery: CONSUMED with canje id, fake consumido',
              red.status == 'CONSUMED' and red.canje_id == c47e and fake.state(c47e) == 'consumido',
              f'{red.status} {red.canje_id} {fake.state(c47e)}')
        check('4.7 recovery: every outbox row of it done',
              all(o.done_at is not None for o in ob(r47e))
              and {o.action for o in ob(r47e)} <= {'confirm', 'consume'})

        # process_outbox never raises and never loses a row.
        o7_id = new4()
        add4(o7_id, BEER4)
        fake.add_canje('470007', RB, 'Mar Paz')
        r47f = apply4(o7_id, '470007')
        close4(o7_id)

        class Boom:
            def __getattr__(self, name):
                def fail(*a, **kw):
                    raise RuntimeError('boom')
                return fail
        loyalty_client.client_from_settings = lambda: Boom()
        out, raised = None, None
        try:
            out = run4()
        except Exception as e:  # noqa: BLE001
            raised = e
        finally:
            loyalty_client.client_from_settings = _orig_client4
        row = ob(r47f)[0]
        check('4.7 a bug while sending: process_outbox does not raise, row kept for retry',
              raised is None and isinstance(out, dict) and row.done_at is None and row.attempts == 1,
              f'{raised!r} {row.attempts} {row.done_at}')
        run4(datetime.now(timezone.utc) + timedelta(hours=2))
        check('4.7 ... and it is sent on the next run', ob(r47f)[0].done_at is not None)

        # Disabled ⇒ process_outbox does nothing.
        o8_id = new4()
        add4(o8_id, BEER4)
        fake.add_canje('470008', RB, 'Noe Paz')
        r47g = apply4(o8_id, '470008')
        close4(o8_id)
        set4('loyalty.enabled', 'false')
        run4()
        check('4.7 loyalty disabled: the outbox is left alone',
              ob(r47g)[0].done_at is None and ob(r47g)[0].attempts == 0)
        set4('loyalty.enabled', 'true')
        run4()

        # Manager removes the reward line (open ticket).
        q2_id = new4()
        add4(q2_id, BEER4)
        cq = fake.add_canje('470009', RB, 'Olga Rey')
        rq = apply4(q2_id, '470009')
        loyalty_svc.release_redemption(red4(rq), mgr.id)
        db.session.commit()
        rel = audits('LOYALTY_RELEASED', rq)
        check('4.7 manual release: RELEASED, ticket discount back to 0, release row',
              red4(rq).status == 'RELEASED' and tk4(q2_id).discount_cents == 0
              and [o.action for o in ob(rq)] == ['release']
              and len(rel) == 1 and (rel[0].after_state or {}).get('reason') == 'manual')
        run4()
        check('4.7 manual release: fake pendiente', fake.state(cq) == 'pendiente')

        # ── 4.9 frequenteasy refuses 'liberar' ⇒ stays RELEASED, never recounts
        w_id = new4('TABLE', TBL[5])
        add4(w_id, SNACK4)
        ws_id = session4(w_id, TBL[5], datetime.now(timezone.utc) - timedelta(minutes=90))

        def free_w():
            db.session.expire_all()
            return db.session.get(PoolTimerSession, ws_id).effective_free_seconds()
        free0 = free_w()
        cw = fake.add_canje('490001', RP, 'Pau Lima')
        rw = apply4(w_id, '490001')
        check('4.9 POOL reward on the running timer: +1800 free seconds', free_w() == free0 + 1800)
        loyalty_svc.release_redemption(red4(rw), mgr.id)
        db.session.commit()
        total_after_release = tk4(w_id).total_cents
        check('4.9 manager removes it: free seconds back to the table baseline', free_w() == free0)
        # frequenteasy consumed it meanwhile, so liberar answers 409 YA_CONSUMIDO.
        requests.post(f'{BASE4}/canjes/{cw}/consumir', headers={'Authorization': f'Bearer {KEY4}'},
                      timeout=4)
        run4()
        red = red4(rw)
        row = ob(rw)[0]
        t = tk4(w_id)
        t.recalculate_totals()
        db.session.commit()
        check('4.9 refused liberar: stays RELEASED with the reason, row done with last_error',
              red.status == 'RELEASED' and 'YA_CONSUMIDO' in (red.review_reason or '')
              and row.done_at is not None and 'YA_CONSUMIDO' in (row.last_error or ''),
              f'{red.status} {red.review_reason} {row.last_error}')
        check('4.9 nothing comes back: same free seconds, same total, discount 0',
              free_w() == free0 and tk4(w_id).total_cents == total_after_release
              and tk4(w_id).discount_cents == 0, f'{free_w()} {tk4(w_id).total_cents}')
        check('4.9 it is on the owner review list (review_items), with the REVIEW ones',
              rw in {x.id for x in loyalty_svc.review_items()}
              and r47b in {x.id for x in loyalty_svc.review_items()}
              and r43 not in {x.id for x in loyalty_svc.review_items()})
        check('4.9 audit LOYALTY_REVIEW with the code',
              any((a.after_state or {}).get('code') == 'YA_CONSUMIDO' for a in audits('LOYALTY_REVIEW', rw)))

        # ── 4.10 key rejected (401) ⇒ retried like an outage, never REVIEW ──
        x_id = new4()
        add4(x_id, BEER4)
        cx = fake.add_canje('491001', RB, 'Quique Sol')
        rx = apply4(x_id, '491001')
        close4(x_id)
        x2_id = new4()
        add4(x2_id, BEER4)
        fake.fail_mode = 'down'
        rx2 = offline4(x2_id, '491002', RB)
        fake.fail_mode = None
        cx2 = fake.add_canje('491002', RB, 'Rita Paz')
        set4('loyalty.api_key', 'sk_wrong_key')
        now = datetime.now(timezone.utc)
        run4(now)
        run4(now + timedelta(hours=2))
        rows = ob(rx) + ob(rx2)
        check('4.10 wrong key: rows pending with LLAVE_RECHAZADA, attempts grow',
              all(o.done_at is None and o.last_error == 'LLAVE_RECHAZADA' and o.attempts >= 1 for o in rows),
              f'{[(o.action, o.done_at, o.last_error, o.attempts) for o in rows]}')
        check('4.10 wrong key: no REVIEW, statuses untouched',
              red4(rx).status == 'CONSUMED' and red4(rx2).status == 'UNCONFIRMED'
              and red4(rx).review_reason is None and red4(rx2).review_reason is None)
        set4('loyalty.api_key', KEY4)
        run4(now + timedelta(hours=5))
        check('4.10 key fixed: the queue drains by itself',
              all(o.done_at is not None for o in ob(rx) + ob(rx2))
              and fake.state(cx) == 'consumido' and fake.state(cx2) == 'aplicado'
              and red4(rx2).status == 'LINKED', f'{fake.state(cx)} {fake.state(cx2)} {red4(rx2).status}')

        # ── 4.11 race: a background confirm commits while a close/drop runs ─
        # Session A (the web request) has already loaded the reward as
        # UNCONFIRMED; session B (the scheduler) then commits the confirm
        # (canje id set, LINKED, confirm row done). The hook must decide on
        # the fresh, locked row: CONSUMED + consume, or RELEASED + release.
        from sqlalchemy.orm import Session as _Session  # noqa: E402

        def race(tid, pin, nombre):
            fake.fail_mode = 'down'
            rid = offline4(tid, pin, RB)
            fake.fail_mode = None
            cid = fake.add_canje(pin, RB, nombre)
            requests.post(f'{BASE4}/canjes/{cid}/aplicar', json={'referenciaExterna': tid},
                          headers={'Authorization': f'Bearer {KEY4}'}, timeout=4)
            t = tk4(tid)
            stale = [x.status for x in t.loyalty_redemptions]
            with _Session(db.engine) as s2:
                s2.execute(text("UPDATE ticket_loyalty_redemptions SET status = 'LINKED', canje_id = :c"
                                " WHERE id = :r"), {'c': cid, 'r': rid})
                s2.execute(text("UPDATE loyalty_outbox SET done_at = now() WHERE redemption_id = :r"
                                " AND action = 'confirm'"), {'r': rid})
                s2.commit()
            return t, rid, cid, stale

        y_id = new4()
        add4(y_id, BEER4)
        t, ry, cy, stale = race(y_id, '492001', 'Tere Gil')
        warns = loyalty_svc.on_ticket_closed(t, mgr.id)
        db.session.commit()
        red = red4(ry)
        check('4.11 close after a concurrent confirm: CONSUMED and a consume queued',
              stale == ['UNCONFIRMED'] and warns == [] and red.status == 'CONSUMED' and red.canje_id == cy
              and [(o.action, o.done_at is None) for o in ob(ry)] == [('confirm', False), ('consume', True)],
              f'{stale} {red.status} {[(o.action, o.done_at) for o in ob(ry)]}')
        run4()
        check('4.11 ... and frequenteasy ends consumido', fake.state(cy) == 'consumido', fake.state(cy))

        z_id = new4()
        add4(z_id, BEER4)
        t, rz, cz, stale = race(z_id, '492002', 'Uri Paz')
        loyalty_svc.on_ticket_dropped(t, 'cancel', mgr.id)
        db.session.commit()
        red = red4(rz)
        check('4.11 drop after a concurrent confirm: RELEASED and a release queued',
              stale == ['UNCONFIRMED'] and red.status == 'RELEASED'
              and [(o.action, o.done_at is None) for o in ob(rz)] == [('confirm', False), ('release', True)],
              f'{stale} {red.status} {[(o.action, o.done_at) for o in ob(rz)]}')
        run4()
        check('4.11 ... and frequenteasy ends pendiente', fake.state(cz) == 'pendiente', fake.state(cz))

        # ── 4.12 POOL rewards: give back after the timer stopped; carry-over ─
        # PER_MINUTE at $60/h: 100 cents a minute, so 30 minutes = 3000 cents.
        tables12 = [Resource(code=f'L5{uuid.uuid4().hex[:5]}', name=f'{t4} Mesa 12-{i}', type='POOL_TABLE',
                             status='AVAILABLE' if i >= 8 else 'IN_USE') for i in range(10)]
        db.session.add_all(tables12)
        db.session.commit()
        T12 = [r.id for r in tables12]
        res4 += T12

        def sess(sid):
            db.session.expire_all()
            return db.session.get(PoolTimerSession, sid)

        def played(s):
            return int((s.end_time - s.start_time).total_seconds())

        def stop12(tid):
            t = tk4(tid)
            s = ticket_ops_svc.stop_timer(t)
            t.recalculate_totals()
            db.session.commit()
            return s.id

        def start12(tid):
            t = tk4(tid)
            s = ticket_ops_svc.start_timer(t)
            t.recalculate_totals()
            db.session.commit()
            return s.id

        # I1: Quitar on a pool reward after its timer stopped.
        now = datetime.now(timezone.utc)
        a12 = new4('TABLE', T12[0])
        sa12 = session4(a12, T12[0], now - timedelta(minutes=90))
        fake.add_canje('412001', RP, 'Cliente Uno')
        ra12 = apply4(a12, '412001')
        stop12(a12)
        s = sess(sa12)
        with_charge, total_before = s.charge_cents, tk4(a12).total_cents
        check('4.12 I1 stopped session: its stored charge has the 30 free minutes',
              s.effective_free_seconds(s.end_time) == 1800
              and with_charge == billing.calculate_charge(s.start_time, s.end_time, 'PER_MINUTE', 6000,
                                                          1800)['charge_cents'], f'{with_charge}')
        r = client.delete(f'{API}/tickets/{a12}/loyalty/{ra12}', headers=HA)
        s = sess(sa12)
        check('4.12 I1 Quitar after the timer stopped: the stored charge rises by the 30 minutes',
              r.status_code == 200 and red4(ra12).status == 'RELEASED'
              and s.charge_cents - with_charge == 3000 and s.effective_free_seconds(s.end_time) == 0,
              f'{r.status_code} {with_charge} -> {s.charge_cents}')
        check('4.12 I1 ... and the ticket total follows (pool time = the stored charge)',
              tk4(a12).pool_time_cents == s.charge_cents and tk4(a12).total_cents - total_before == 3000,
              f'{tk4(a12).pool_time_cents} {tk4(a12).total_cents} vs {total_before}')
        ra = [x for x in AuditLog.query.filter_by(action='POOL_CHARGE_RECALCULATED').all()
              if x.entity_id == sa12]
        check('4.12 I1 the charge change has an audit row',
              len(ra) == 1 and ra[0].before_state['charge_cents'] == with_charge
              and ra[0].after_state['charge_cents'] == with_charge + 3000)

        # I1 through force-close: the stopped session's charge loses the minutes too.
        b12 = new4('TABLE', T12[1])
        sb12 = session4(b12, T12[1], now - timedelta(minutes=90))
        fake.add_canje('412002', RP, 'Cliente Dos')
        rb12 = apply4(b12, '412002')
        stop12(b12)
        with_charge = sess(sb12).charge_cents
        r = client.post(f'{API}/tickets/{b12}/force-close', headers=HA, json={'reason': 'prueba'})
        s = sess(sb12)
        check('4.12 I1 force-close after the timer stopped: RELEASED, charge +3000, total = pool charge',
              r.status_code == 200 and red4(rb12).status == 'RELEASED'
              and s.charge_cents - with_charge == 3000 and tk4(b12).status == 'CLOSED'
              and tk4(b12).pool_time_cents == s.charge_cents and tk4(b12).total_cents == s.charge_cents,
              f'{r.status_code} {with_charge} -> {s.charge_cents}; {tk4(b12).total_cents}')

        # I1 through void-timer: an earlier stopped session keeps no reward minutes.
        v12 = new4('TABLE', T12[2])
        sv1 = session4(v12, T12[2], now - timedelta(minutes=90))
        fake.add_canje('412003', RP, 'Cliente Tres')
        rv12 = apply4(v12, '412003')
        stop12(v12)
        with_charge = sess(sv1).charge_cents
        start12(v12)
        r = client.post(f'{API}/tickets/{v12}/void-timer', headers=HA)
        s = sess(sv1)
        check('4.12 I1 void-timer closes the ticket: RELEASED, earlier session charge +3000, totals follow',
              r.status_code == 200 and red4(rv12).status == 'RELEASED' and tk4(v12).status == 'CLOSED'
              and s.charge_cents - with_charge == 3000 and tk4(v12).pool_time_cents == s.charge_cents,
              f'{r.status_code} {with_charge} -> {s.charge_cents}; {tk4(v12).pool_time_cents}')

        # I4: 30-minute reward, 10 minutes played, stop and start again.
        c12 = new4('TABLE', T12[3])
        sc1 = session4(c12, T12[3], datetime.now(timezone.utc) - timedelta(minutes=10))
        fake.add_canje('412004', RP, 'Cliente Cuatro')
        rc12 = apply4(c12, '412004')
        stop12(c12)
        sc2 = start12(c12)
        s1, s2 = sess(sc1), sess(sc2)
        p1 = played(s1)
        f1, f2 = s1.effective_free_seconds(s1.end_time), s2.effective_free_seconds()
        check('4.12 I4 stop/start: the first session takes its 10 minutes, the next one the other 20',
              595 <= p1 <= 660 and f1 == p1 and f2 == 1800 - p1 and s1.charge_cents == 0,
              f'played {p1}: {f1} + {f2}; charge {s1.charge_cents}')
        alloc = loyalty_svc.pool_allocation(tk4(c12))
        check('4.12 I4 the grant is split once: the parts add up to 30 minutes',
              sum(alloc[rc12].values()) == 1800 and alloc[rc12] == {sc1: p1, sc2: 1800 - p1}, str(alloc))

        # I4: a ticket moved to another pool table keeps the rest.
        d12 = new4('TABLE', T12[4])
        sd1 = session4(d12, T12[4], datetime.now(timezone.utc) - timedelta(minutes=10))
        fake.add_canje('412005', RP, 'Cliente Cinco')
        apply4(d12, '412005')
        r = client.post(f'{API}/tickets/{d12}/transfer', headers=HA, json={'target_resource_id': T12[8]})
        db.session.expire_all()
        s1 = sess(sd1)
        s2 = PoolTimerSession.query.filter_by(ticket_id=d12, end_time=None).one()
        p1 = played(s1)
        check('4.12 I4 transfer to another pool table: the new session gets the unused minutes',
              r.status_code == 200 and s2.resource_id == T12[8]
              and s1.effective_free_seconds(s1.end_time) == p1 and s2.effective_free_seconds() == 1800 - p1
              and s1.charge_cents == 0, f'{r.status_code} played {p1}: {s2.effective_free_seconds()}')

        # I4: reward applied after every session ended: the minutes wait for the next session.
        g12 = new4('TABLE', T12[9])
        now = datetime.now(timezone.utc)
        sg1 = session4(g12, T12[9], now - timedelta(minutes=120), now - timedelta(minutes=60))
        fake.add_canje('412006', RP, 'Cliente Seis')
        rg12 = apply4(g12, '412006')
        check('4.12 I4 applied after every session ended: no session takes the minutes yet',
              loyalty_svc.anchor_session(tk4(g12), red4(rg12)) is None
              and sess(sg1).effective_free_seconds() == 0 and sess(sg1).charge_cents == 6000)
        sg2 = start12(g12)
        check('4.12 I4 ... the next session started gets the 30 minutes; the ended one stays as it was',
              sess(sg2).effective_free_seconds() == 1800 and sess(sg1).effective_free_seconds() == 0
              and sess(sg1).charge_cents == 6000
              and loyalty_svc.anchor_session(tk4(g12), red4(rg12)).id == sg2)

        # I4: never more than a session's billable time; two rewards share it.
        h12 = new4('TABLE', T12[5])
        sh1 = session4(h12, T12[5], datetime.now(timezone.utc) - timedelta(minutes=10))
        db.session.execute(text("UPDATE pool_timer_sessions SET promo_free_seconds = 300 WHERE id = :i"),
                           {'i': sh1})
        db.session.commit()
        fake.add_canje('412007', RP, 'Cliente Siete')
        fake.add_canje('412008', RP, 'Cliente Ocho')
        rh1, rh2 = apply4(h12, '412007'), apply4(h12, '412008')
        stop12(h12)
        sh2 = start12(h12)
        s1 = sess(sh1)
        p1 = played(s1)
        alloc = loyalty_svc.pool_allocation(tk4(h12))
        on1 = alloc[rh1].get(sh1, 0) + alloc[rh2].get(sh1, 0)
        check('4.12 I4 a stopped session takes at most what it played minus its own free seconds',
              on1 == p1 - 300 and alloc[rh1] == {sh1: p1 - 300, sh2: 1800 - (p1 - 300)}
              and alloc[rh2] == {sh2: 1800} and s1.effective_free_seconds(s1.end_time) == p1
              and sess(sh2).effective_free_seconds() == 3600 - (p1 - 300) and s1.charge_cents == 0,
              f'played {p1}: {alloc}')

        # I4 at close: the saving is what the customer saved over every session.
        e12 = new4('TABLE', T12[6])
        now = datetime.now(timezone.utc)
        t0 = now - timedelta(minutes=60)
        se1 = session4(e12, T12[6], t0, t0 + timedelta(minutes=10))
        se2 = session4(e12, T12[6], t0 + timedelta(minutes=20))
        fake.add_canje('412009', RP, 'Cliente Nueve')
        re12 = apply4(e12, '412009')
        # As if the reward was applied 5 minutes into the first session.
        db.session.execute(text("UPDATE ticket_loyalty_redemptions SET created_at = :c WHERE id = :i"),
                           {'c': t0 + timedelta(minutes=5), 'i': re12})
        db.session.commit()
        s1 = sess(se1)
        s1.charge_cents = ticket_ops_svc._charge(s1, s1.end_time)['charge_cents']
        db.session.commit()
        check('4.12 I4 the first session (10 min) takes 10 of the 30 minutes', sess(se1).charge_cents == 0
              and loyalty_svc.pool_allocation(tk4(e12))[re12] == {se1: 600, se2: 1200})
        r = close4(e12)
        s1, s2 = sess(se1), sess(se2)
        without = sum(billing.calculate_charge(x.start_time, x.end_time, 'PER_MINUTE', 6000, 0)['charge_cents']
                      for x in (s1, s2))
        red = red4(re12)
        check('4.12 I4 close: CONSUMED, pool_saved_cents = 10 min + 20 min = 3000 (both sessions)',
              r.status_code == 200 and red.status == 'CONSUMED' and red.pool_saved_cents == 3000
              and without - (s1.charge_cents + s2.charge_cents) == 3000
              and tk4(e12).pool_time_cents == s1.charge_cents + s2.charge_cents,
              f'{red.status} {red.pool_saved_cents}; {without} vs {s1.charge_cents}+{s2.charge_cents}')

        # I4 + goal 9: a reward used at close never carries into a session played after a reopen.
        k12 = new4('TABLE', T12[7])
        sk1 = session4(k12, T12[7], datetime.now(timezone.utc) - timedelta(minutes=10))
        fake.add_canje('412010', RP, 'Cliente Diez')
        rk12 = apply4(k12, '412010')
        r = close4(k12)
        p1 = played(sess(sk1))
        check('4.12 I4 closed after 10 of 30 minutes: CONSUMED, 10 minutes saved',
              r.status_code == 200 and red4(rk12).status == 'CONSUMED'
              and red4(rk12).pool_saved_cents == billing.calculate_charge(
                  sess(sk1).start_time, sess(sk1).end_time, 'PER_MINUTE', 6000, 0)['charge_cents'],
              f'{red4(rk12).status} {red4(rk12).pool_saved_cents}')
        db.session.execute(text("UPDATE tickets SET status = 'OPEN', closed_at = NULL WHERE id = :t"),
                           {'t': k12})
        db.session.commit()
        sk2 = session4(k12, T12[7], datetime.now(timezone.utc) + timedelta(seconds=1))
        check('4.12 I4 reopened ticket: a new session gets none of the consumed reward\'s rest',
              sess(sk2).effective_free_seconds() == 0
              and loyalty_svc.pool_allocation(tk4(k12))[rk12] == {sk1: p1},
              f'{sess(sk2).effective_free_seconds()}')

        # I4: removing a manual gift on an earlier session shifts the carried
        # minutes; a later stopped session's stored charge follows.
        m_res = Resource(code=f'L6{uuid.uuid4().hex[:5]}', name=f'{t4} Mesa 12-m', type='POOL_TABLE',
                         status='IN_USE')
        db.session.add(m_res)
        db.session.commit()
        res4.append(m_res.id)
        m12 = new4('TABLE', m_res.id)
        now = datetime.now(timezone.utc)
        t0 = now - timedelta(minutes=90)
        sm1 = session4(m12, m_res.id, t0, t0 + timedelta(minutes=10))
        sm2 = session4(m12, m_res.id, t0 + timedelta(minutes=20), t0 + timedelta(minutes=50))
        fake.add_canje('412011', RP, 'Cliente Once')
        rm12 = apply4(m12, '412011')
        db.session.execute(text("UPDATE ticket_loyalty_redemptions SET created_at = :c WHERE id = :i"),
                           {'c': t0 + timedelta(minutes=5), 'i': rm12})
        db.session.execute(text("UPDATE pool_timer_sessions SET manual_free_seconds = 300 WHERE id = :i"),
                           {'i': sm1})
        db.session.commit()
        for sid in (sm1, sm2):  # stored charges as if each session stopped with this split
            x = sess(sid)
            x.charge_cents = ticket_ops_svc._charge(x, x.end_time)['charge_cents']
            db.session.commit()
        m2_before = sess(sm2).charge_cents
        check('4.12 I4 gift of 5 min on a 10-min session: it takes 5 reward min, the next one 25',
              loyalty_svc.pool_allocation(tk4(m12))[rm12] == {sm1: 300, sm2: 1500}
              and sess(sm1).charge_cents == 0 and m2_before == 500)
        t = tk4(m12)
        ticket_ops_svc.remove_free_time(t)
        t.recalculate_totals()
        db.session.commit()
        check('4.12 I4 gift removed: the first session takes 10 reward min, the later stopped one '
              'now 20 and its stored charge rises by 5 min (500)',
              loyalty_svc.pool_allocation(tk4(m12))[rm12] == {sm1: 600, sm2: 1200}
              and sess(sm1).charge_cents == 0 and sess(sm2).charge_cents == m2_before + 500
              and tk4(m12).pool_time_cents == sess(sm2).charge_cents,
              f'{sess(sm2).charge_cents} vs {m2_before}')

        # ── 4.8 the scheduler always has the loyalty_outbox job ─────────────
        from apscheduler.triggers.interval import IntervalTrigger  # noqa: E402
        prev = os.environ.get('SCHEDULED_REPORTS')
        try:
            os.environ['SCHEDULED_REPORTS'] = 'off'
            import scheduler as sched_mod  # noqa: E402
            s = sched_mod.build_scheduler('UTC')
            jobs = {jb.id: jb for jb in s.get_jobs()}
            lj = jobs.get('loyalty_outbox')
            check('4.8 SCHEDULED_REPORTS=off: loyalty_outbox job every 60 s, no report jobs',
                  lj is not None and isinstance(lj.trigger, IntervalTrigger)
                  and lj.trigger.interval == timedelta(seconds=60)
                  and set(jobs) == {'loyalty_outbox', 'loyalty_rewards'}, f'{sorted(jobs)}')
            rj = jobs.get('loyalty_rewards')
            check('4.8 the hourly rewards check is always scheduled and runs the check',
                  rj is not None and isinstance(rj.trigger, IntervalTrigger)
                  and rj.trigger.interval == timedelta(hours=1)
                  and rj.func is sched_mod.run_loyalty_rewards_check)
            check('4.8 the rewards check first runs right at start (not after an hour)',
                  rj is not None and getattr(rj, 'next_run_time', None) is not None)
            check('4.8 the outbox job keeps its normal first run',
                  lj is not None and getattr(lj, 'next_run_time', None) is None)
            check('4.8 the scheduler is built, not started', not s.running)
            check('4.8 the job runs the outbox sender', lj is not None
                  and lj.func is sched_mod.run_loyalty_outbox)
            os.environ['SCHEDULED_REPORTS'] = 'on'
            jobs = {jb.id for jb in sched_mod.build_scheduler('UTC').get_jobs()}
            check('4.8 SCHEDULED_REPORTS=on: reports + loyalty_outbox',
                  jobs == {'loyalty_outbox', 'loyalty_rewards', 'daily_report', 'weekly_purchase_forecast'},
                  f'{sorted(jobs)}')
        finally:
            if prev is None:
                os.environ.pop('SCHEDULED_REPORTS', None)
            else:
                os.environ['SCHEDULED_REPORTS'] = prev
    finally:
        loyalty_client.client_from_settings = _orig_client4
        fake.fail_mode = None
        db.session.rollback()
        db.session.execute(text(
            "DELETE FROM loyalty_outbox WHERE redemption_id IN (SELECT id FROM ticket_loyalty_redemptions"
            " WHERE ticket_id = ANY(:t))"), {'t': ids4})
        db.session.execute(text("DELETE FROM ticket_loyalty_redemptions WHERE ticket_id = ANY(:t)"),
                           {'t': ids4})
        db.session.execute(text("DELETE FROM loyalty_reward_links WHERE reward_id LIKE :p"), {'p': f'{t4}-%'})
        db.session.execute(text("DELETE FROM settings WHERE key LIKE 'loyalty.%'"))
        db.session.execute(text("UPDATE pool_timer_sessions SET status = 'COMPLETED', end_time = now()"
                                " WHERE ticket_id = ANY(:t) AND end_time IS NULL"), {'t': ids4})
        db.session.execute(text("UPDATE tickets SET status = 'VOID', resource_id = NULL"
                                " WHERE id = ANY(:t) AND status = 'OPEN'"), {'t': ids4})
        db.session.execute(text("UPDATE menu_items SET is_active = false WHERE id = ANY(:m)"), {'m': menu4})
        db.session.execute(text("UPDATE resources SET is_active = false, status = 'AVAILABLE'"
                                " WHERE id = ANY(:r)"), {'r': res4})
        if moved_session is not None:
            db.session.execute(text("UPDATE cash_sessions SET opened_at = :o WHERE id = :i"),
                               {'i': moved_session[0], 'o': moved_session[1]})
        db.session.commit()
        server4.shutdown()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
