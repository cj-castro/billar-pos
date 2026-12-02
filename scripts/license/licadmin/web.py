"""Página web local de licencias. Solo corre en 127.0.0.1, en la Mac del dueño."""
import base64
import hmac
import json
import os
import secrets
import sqlite3
from datetime import date, datetime, timezone

from flask import Flask, abort, g, redirect, render_template, request, url_for

from . import service
from .service import Fail
from .store import open_db

MONTHS_ES = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic']


def fmt_money(cents):
    """Centavos enteros a '$1,500' (centavos solo si no son cero)."""
    if cents is None:
        return '—'
    whole, frac = divmod(int(cents), 100)
    return f'${whole:,}' + (f'.{frac:02d}' if frac else '')


def fmt_short_date(iso):
    try:
        y, m, d = (iso or '')[:10].split('-')
        return f'{int(d)} {MONTHS_ES[int(m) - 1]}'
    except (ValueError, IndexError):
        return iso or '—'


METHOD_LABELS = {'transfer': 'transferencia', 'cash': 'efectivo', 'card': 'tarjeta', 'oxxo': 'OXXO'}


def fmt_method(method):
    return METHOD_LABELS.get(method, method or '—')


def fmt_date(iso):
    """'2026-12-06' a '6 dic 2026'."""
    try:
        y, m, d = (iso or '')[:10].split('-')
        return f'{int(d)} {MONTHS_ES[int(m) - 1]} {int(y)}'
    except (ValueError, IndexError):
        return iso or '—'


def fmt_datetime(iso):
    """'2026-12-02T16:50:00Z' (UTC) a '2 dic 2026, 10:50' en la hora local."""
    try:
        when = datetime.strptime(iso or '', '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).astimezone()
    except ValueError:
        return iso or '—'
    return f'{fmt_date(when.date().isoformat())}, {when:%H:%M}'


def fmt_due(iso):
    """Días hasta la fecha de pago: 'vence hoy', 'en 4 días', 'venció hace 8 días'."""
    try:
        days = (date.fromisoformat((iso or '')[:10]) - service.today()).days
    except ValueError:
        return ''
    if days == 0:
        return 'vence hoy'
    if days == 1:
        return 'vence mañana'
    if days > 1:
        return f'en {days} días'
    if days == -1:
        return 'venció ayer'
    return f'venció hace {-days} días'


def fmt_last_payment(p):
    if not p:
        return '—'
    return f"{fmt_short_date(p['date'])} · {fmt_method(p['method'])} · {fmt_money(p['amount_cents'])}"


def _license_install_id(code):
    """Install ID escrito en un código ya emitido (solo lectura, sin verificar firma)."""
    try:
        part = code.split('.')[1]
        return json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4))).get('install_id')
    except Exception:
        return None


def fmt_amount_text(cents):
    """Centavos a texto editable '1,500' o '1,600.50' (sin signo de pesos)."""
    return fmt_money(cents).replace('$', '') if cents is not None else ''


OLD_MSG = 'Reemplazado por un código más nuevo: no se puede publicar este.'


def create_app(*, db_path, token, port):
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
    allowed_hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}

    app.jinja_env.filters['money'] = fmt_money
    app.jinja_env.filters['shortdate'] = fmt_short_date
    app.jinja_env.filters['lastpay'] = fmt_last_payment
    app.jinja_env.filters['amounttext'] = fmt_amount_text
    app.jinja_env.filters['fecha'] = fmt_date
    app.jinja_env.filters['fechahora'] = fmt_datetime
    app.jinja_env.filters['vence'] = fmt_due
    app.jinja_env.filters['metodo'] = fmt_method

    def db():
        if 'db' not in g:
            g.db = open_db(db_path)
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        conn = g.pop('db', None)
        if conn is not None:
            conn.close()

    @app.before_request
    def guard():
        if (request.host or '').lower() not in allowed_hosts:
            abort(403)
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            sent = request.form.get('csrf', '')
            if not hmac.compare_digest(sent.encode(), token.encode()):
                abort(403)

    @app.after_request
    def headers(resp):
        resp.headers['Cache-Control'] = 'no-store'
        resp.headers['X-Frame-Options'] = 'DENY'
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        resp.headers['Referrer-Policy'] = 'no-referrer'
        resp.headers['Content-Security-Policy'] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; form-action 'self'; "
            "frame-ancestors 'none'; base-uri 'none'")
        return resp

    # El arranque en Docker avisa con esta variable que falta el token; el token nunca se lee aquí.
    token_missing = (os.environ.get('BILLAR_LICENSE_TOKEN_MISSING') == '1'
                     and os.environ.get('BILLAR_LICENSE_TEST') != '1')
    folder = os.path.dirname(os.path.abspath(db_path))
    notice = {'backup': None}  # resultado del último respaldo; se muestra una sola vez

    def safe_backup_status():
        """'clean', 'dirty', 'no-git' o 'error' (git no funciona: nunca se oculta)."""
        try:
            status = service.backup_status(folder)
        except Exception:
            return 'error'
        if status == 'no-git' and os.path.exists(os.path.join(folder, '.git')):
            return 'error'  # hay .git pero git falla
        return status

    @app.context_processor
    def inject():
        return {'csrf': token, 'token_missing': token_missing, 'backup_state': safe_backup_status(),
                'test_mode': os.environ.get('BILLAR_LICENSE_TEST') == '1',
                'backup_result': notice.pop('backup', None), 'export_error': service.last_export_error()}

    @app.errorhandler(403)
    def forbidden(_e):
        return 'Prohibido.', 403

    @app.errorhandler(404)
    def not_found(_e):
        return render_template('base.html', not_found=True), 404

    def bar_or_404(bar_id):
        try:
            return service.get_bar(db(), bar_id)
        except Fail:
            abort(404)

    def bar_page(bar_id, error=None, status=200):
        bar = bar_or_404(bar_id)
        stale = False
        if bar['licenses']:
            stale = _license_install_id(bar['licenses'][0]['code']) not in (None, bar['install_id'])
        html = render_template('bar.html', bar=bar, error=error, install_changed=stale)
        return html, status

    # -------------------------------------------------------------- list

    @app.get('/')
    def index():
        show_archived = request.args.get('archivados') == '1'
        bars = service.list_bars(db(), include_archived=show_archived)
        return render_template('list.html', bars=bars, show_archived=show_archived)

    # -------------------------------------------------------------- plans

    def plan_or_404(plan_id):
        for p in service.list_plans(db(), include_inactive=True):
            if p['id'] == plan_id:
                return p
        abort(404)

    def plan_options(current_id=None):
        """Planes activos, más el plan que el bar ya tiene aunque esté desactivado."""
        return [p for p in service.list_plans(db(), include_inactive=True)
                if p['active'] or p['id'] == current_id]

    def parse_plan_id(text):
        text = (text or '').strip()
        if not text:
            return None
        if not text.isascii() or not text.isdigit():
            raise Fail('El plan no es válido.')
        return int(text)

    def plan_fields():
        f = request.form
        v = {k: f.get(k, '') for k in ('name', 'months', 'price')}
        try:
            months = int(v['months'].strip())
        except ValueError:
            raise Fail('Los meses del plan deben ser un número entero de 1 a 36.')
        price = service.parse_amount(v['price'])
        if price is None:
            raise Fail('El plan necesita un precio (puede ser 0).')
        return v, v['name'], months, price

    @app.get('/planes')
    def plans_list():
        show_inactive = request.args.get('inactivos') == '1'
        return render_template('plans.html', plans=service.list_plans(db(), include_inactive=show_inactive),
                               show_inactive=show_inactive)

    @app.route('/planes/nuevo', methods=['GET', 'POST'])
    def plan_new():
        if request.method == 'GET':
            return render_template('plan_form.html', mode='new', v={}, error=None)
        v = {k: request.form.get(k, '') for k in ('name', 'months', 'price')}
        try:
            v, name, months, price = plan_fields()
            service.add_plan(db(), name, months, price)
        except Fail as exc:
            return render_template('plan_form.html', mode='new', v=v, error=str(exc))
        return redirect(url_for('plans_list'), 302)

    @app.route('/planes/<int:plan_id>/editar', methods=['GET', 'POST'])
    def plan_edit(plan_id):
        plan = plan_or_404(plan_id)
        if request.method == 'GET':
            return render_template('plan_form.html', mode='edit', plan=plan, error=None,
                                   v={'name': plan['name'], 'months': plan['months'],
                                      'price': fmt_amount_text(plan['price_cents'])})
        v = {k: request.form.get(k, '') for k in ('name', 'months', 'price')}
        try:
            v, name, months, price = plan_fields()
            service.edit_plan(db(), plan_id, name=name, months=months, price_cents=price)
        except Fail as exc:
            return render_template('plan_form.html', mode='edit', plan=plan, v=v, error=str(exc))
        return redirect(url_for('plans_list'), 302)

    @app.post('/planes/<int:plan_id>/desactivar')
    def plan_deactivate(plan_id):
        plan_or_404(plan_id)
        service.set_plan_active(db(), plan_id, False)
        return redirect(url_for('plans_list'), 302)

    @app.post('/planes/<int:plan_id>/activar')
    def plan_activate(plan_id):
        plan_or_404(plan_id)
        service.set_plan_active(db(), plan_id, True)
        return redirect(url_for('plans_list', inactivos=1), 302)

    # -------------------------------------------------------------- new bar

    def form_values():
        f = request.form
        return {k: f.get(k, '') for k in ('bar_id', 'name', 'contact_name', 'phone', 'install_id',
                                           'notes', 'plan_id')} | {'perpetual': f.get('perpetual') == '1'}

    def bar_form_page(mode, v, error, bar=None):
        current = bar['plan_id'] if bar else None
        v = dict(v)
        v['plan_id'] = str(v.get('plan_id') if v.get('plan_id') is not None else '')
        return render_template('bar_form.html', mode=mode, bar=bar, v=v, error=error,
                               plans=plan_options(current))

    @app.route('/bar/nuevo', methods=['GET', 'POST'])
    def bar_new():
        if request.method == 'GET':
            return bar_form_page('new', {}, None)
        v = form_values()
        try:
            plan_id = parse_plan_id(v['plan_id'])
            bar = service.add_bar(db(), v['bar_id'], v['name'], v['install_id'], contact_name=v['contact_name'],
                            phone=v['phone'], plan_id=plan_id,
                            perpetual=v['perpetual'], notes=v['notes'])
        except Fail as exc:
            return bar_form_page('new', v, str(exc))
        bar_id = bar['id']
        if v['perpetual']:
            try:
                lic = service.issue_code(db(), bar_id)
            except Fail as exc:
                return bar_page(bar_id, error=f'El bar quedó guardado, pero no se creó el código: {exc}')
            publish_new(lic['license_id'])
            return redirect(url_for('license_screen', license_id=lic['license_id']), 302)
        return redirect(url_for('bar_detail', bar_id=bar_id), 302)

    # -------------------------------------------------------------- bar page

    @app.get('/bar/<bar_id>')
    def bar_detail(bar_id):
        return bar_page(bar_id)

    @app.route('/bar/<bar_id>/editar', methods=['GET', 'POST'])
    def bar_edit(bar_id):
        bar = bar_or_404(bar_id)
        if request.method == 'GET':
            return bar_form_page('edit', bar, None, bar)
        v = form_values()
        v['perpetual'] = request.form.get('perpetual') == '1'
        error = None
        if v['perpetual'] != bar['perpetual'] and request.form.get('confirmar') != '1':
            error = ('Cambiar "Sin vencimiento" necesita confirmación. Marca la casilla '
                     '"Confirmo el cambio" y guarda otra vez.')
        else:
            try:
                service.edit_bar(db(), bar_id, name=v['name'], contact_name=v['contact_name'],
                                 phone=v['phone'], notes=v['notes'], plan_id=parse_plan_id(v['plan_id']),
                                 perpetual=v['perpetual'])
            except Fail as exc:
                error = str(exc)
        if error:
            return bar_form_page('edit', v, error, bar)
        return redirect(url_for('bar_detail', bar_id=bar_id), 302)

    @app.post('/bar/<bar_id>/install')
    def bar_install(bar_id):
        bar_or_404(bar_id)
        try:
            service.set_install(db(), bar_id, request.form.get('install_id', ''))
        except Fail as exc:
            return bar_page(bar_id, error=str(exc))
        return redirect(url_for('bar_detail', bar_id=bar_id), 302)

    @app.post('/bar/<bar_id>/archivar')
    def bar_archive(bar_id):
        bar_or_404(bar_id)
        service.set_archived(db(), bar_id, True)
        return redirect(url_for('index'), 302)

    @app.post('/bar/<bar_id>/reactivar')
    def bar_reactivate(bar_id):
        bar_or_404(bar_id)
        service.set_archived(db(), bar_id, False)
        return redirect(url_for('bar_detail', bar_id=bar_id), 302)

    # -------------------------------------------------------------- payments and codes

    def new_nonce():
        return secrets.token_urlsafe(16)

    def pay_form(bar, error=None, v=None):
        v = dict(v or {'months': '1', 'method': 'transfer', 'amount': '', 'note': '', 'cantidad': '1',
                       'plan_id': str(bar['plan_id'] or '')})
        plans = plan_options(bar['plan_id'])
        chosen = next((p for p in plans if str(p['id']) == v.get('plan_id')), None)
        try:
            qty = int((v.get('cantidad') or '1').strip())
        except ValueError:
            qty = 1
        qty = max(qty, 1)
        shown_months = chosen['months'] * qty if chosen else None
        shown_price = chosen['price_cents'] * qty if chosen else None
        return render_template('payment.html', bar=bar, error=error, v=v, nonce=new_nonce(),
                               methods=service.METHODS, plans=plans, shown_months=shown_months,
                               shown_price=shown_price)

    def publish_new(license_row_id):
        """Publica el código recién emitido (si aún no está publicado)."""
        row = db().execute('SELECT published_at FROM licenses WHERE license_id=?', (license_row_id,)).fetchone()
        if row and not row['published_at']:
            service.publish_license(db(), license_row_id)

    @app.route('/bar/<bar_id>/pago', methods=['GET', 'POST'])
    def bar_payment(bar_id):
        bar = bar_or_404(bar_id)
        if request.method == 'GET':
            if bar['archived']:
                return bar_page(bar_id, error='Este bar está archivado. Desarchívalo primero.')
            return pay_form(bar)
        f = request.form
        v = {k: f.get(k, '') for k in ('months', 'method', 'amount', 'note', 'cantidad', 'plan_id')}
        try:
            plan_id = parse_plan_id(v['plan_id'])
            try:
                quantity = int((v['cantidad'] or '1').strip())
            except ValueError:
                raise Fail('La cantidad debe ser un número entero de 1 o más.')
            months = None  # con plan, los meses los calcula el servidor (plan x cantidad)
            if plan_id is None and (v['months'] or '').strip():
                try:
                    months = int(v['months'].strip())
                except ValueError:
                    raise Fail('Los meses deben ser 1 o más.')
            if plan_id is None and months is None:
                raise Fail('Elige un plan o escribe los meses.')
            amount = service.parse_amount(v['amount'])
            result = service.pay_and_issue(db(), bar_id, plan_id=plan_id, quantity=quantity, months=months,
                                           method=v['method'], amount_cents=amount,
                                           note=v['note'].strip(), nonce=f.get('nonce') or None)
        except Fail as exc:
            return pay_form(bar, error=str(exc), v=v)
        lic = result['license']
        if lic:
            publish_new(lic['license_id'])
            return redirect(url_for('license_screen', license_id=lic['license_id']), 302)
        if result['sign_error']:
            return bar_page(bar_id, error=f"El pago quedó guardado, pero no se creó el código: {result['sign_error']}")
        return redirect(url_for('bar_detail', bar_id=bar_id), 302)

    @app.post('/bar/<bar_id>/codigo')
    def bar_code(bar_id):
        bar_or_404(bar_id)
        try:  # siempre un código nuevo (license_id y issued_at nuevos), sin registrar pago
            lic_id = service.issue_code(db(), bar_id)['license_id']
            publish_new(lic_id)
        except Fail as exc:
            return bar_page(bar_id, error=str(exc))
        return redirect(url_for('license_screen', license_id=lic_id), 302)

    def license_page(license_id, error=None, status=200):
        lic = db().execute('SELECT * FROM licenses WHERE license_id=?', (license_id,)).fetchone()
        if not lic:
            abort(404)
        bar = service.get_bar(db(), lic['bar_id'])
        latest = bar['licenses'][0]['license_id']
        is_latest = latest == license_id
        wa = service.whatsapp_url(bar['phone'], bar['name'], lic['code'], lic['paid_until']) if is_latest else None
        html = render_template('license.html', bar=bar, lic=dict(lic), latest_id=latest, is_latest=is_latest,
                               wa=wa, error=error)
        return html, status

    @app.get('/licencia/<license_id>')
    def license_screen(license_id):
        return license_page(license_id)

    @app.post('/licencia/<license_id>/publicar')
    def license_publish(license_id):
        lic = db().execute('SELECT bar_id FROM licenses WHERE license_id=?', (license_id,)).fetchone()
        if not lic:
            abort(404)
        if service.get_bar(db(), lic['bar_id'])['licenses'][0]['license_id'] != license_id:
            # publicar uno viejo pisaría la imagen del bar con un pagado-hasta menor
            return license_page(license_id, error=OLD_MSG, status=409)
        service.publish_license(db(), license_id)
        return redirect(url_for('license_screen', license_id=license_id), 302)

    @app.post('/respaldar')
    def backup_now():
        state = safe_backup_status()
        if state == 'no-git':
            notice['backup'] = {'ok': False, 'text': 'Esta carpeta no es un repositorio git.'}
        elif state == 'error':
            notice['backup'] = {'ok': False, 'text': 'No se pudo revisar git.'}
        else:
            ok, output = service.backup(folder)
            notice['backup'] = ({'ok': True, 'text': 'Respaldo hecho: los datos quedaron guardados y subidos.'}
                                if ok else {'ok': False, 'text': 'No se pudo respaldar.', 'detail': output})
        return redirect(url_for('index'), 302)

    return app
