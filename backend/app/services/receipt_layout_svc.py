"""Receipt layout for the on-screen preview.

A faithful port of ``format_receipt_escpos`` and its helpers in
``scripts/print_agent/print_agent.py`` (the 58 mm thermal printer, 32
characters per line). It returns styled lines instead of ESC/POS bytes, so the
screen shows what the paper shows. Odd agent behaviour is kept on purpose
(English labels, the ``fmt_date`` format, ``two_col`` truncation, the CP850
replacement round trip). ``tests/test_receipt_preview.py`` proves the two stay
equal. If you change the agent's layout, change this file too.

Only the first header line differs: it shows the venue name. There is no logo.
"""
from datetime import datetime

CHARS = 32
DEFAULT_VENUE_NAME = 'BOLA 8 POOL CLUB'


def _cp850(text):
    """What the printer would print: CP850, unknown characters become '?'."""
    return text.encode('cp850', errors='replace').decode('cp850')


def fmt_cents(cents):
    return f'${cents/100:.2f}'


def fmt_dur(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    return f'{h}h {m}m' if h else f'{m}m'


def fmt_date(iso):
    try:
        dt = datetime.fromisoformat(iso.replace('Z', '+00:00'))
        return dt.strftime('%d %b %Y  %I:%M %p')
    except Exception:
        return iso[:16] if iso else ''


def applied_promotions(data):
    promos = data.get('applied_promotions') or []
    if not isinstance(promos, list):
        return []
    return [p for p in promos if isinstance(p, dict) and (p.get('discount_cents') or 0) > 0]


def _group_modifiers(mods, multiplier=1):
    mult = max(1, int(multiplier or 1))
    seen = {}
    for m in mods:
        n = m.get('name', '')
        if n:
            seen[n] = seen.get(n, 0) + mult
    return [{'name': n, 'count': c} for n, c in seen.items()]


def _group_line_items(items):
    grouped = {}
    for item in items:
        base_key = f"{item.get('menu_item_name')}::{item.get('unit_price_cents', 0)}"
        mod_key = '|'.join(sorted(m.get('name', '') for m in (item.get('modifiers') or [])))
        var_key = f"{mod_key}::{item.get('notes') or ''}"
        if base_key not in grouped:
            grouped[base_key] = {
                'name': item.get('menu_item_name') or 'Item',
                'quantity': 0,
                'unit_price_cents': item.get('unit_price_cents', 0),
                'variants': {},
                'status': item.get('status', ''),
                'promotions': {},
            }
        g = grouped[base_key]
        g['quantity'] += item.get('quantity', 1)
        for p in (item.get('promotions') or []):
            pname = p.get('name') or 'Promocion'
            g['promotions'][pname] = g['promotions'].get(pname, 0) + (p.get('discount_cents') or 0)
        if var_key not in g['variants']:
            g['variants'][var_key] = {
                'modifiers': item.get('modifiers') or [],
                'notes': item.get('notes') or '',
                'quantity': 0,
            }
        g['variants'][var_key]['quantity'] += item.get('quantity', 1)
    for g in grouped.values():
        g['variants'] = list(g['variants'].values())
    return list(grouped.values())


def _wrap_venue(name, width=CHARS // 2):
    """Double-size text holds half the characters per line. Word-wrap the venue
    name to that width; a word longer than the width is cut into pieces."""
    lines, cur = [], ''
    for word in (name or '').split():
        while len(word) > width:
            if cur:
                lines.append(cur)
                cur = ''
            lines.append(word[:width])
            word = word[width:]
        if not cur:
            cur = word
        elif len(cur) + 1 + len(word) <= width:
            cur += ' ' + word
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines or ['']


class _Out:
    """Collects styled lines. Style state mirrors the ESC/POS commands."""

    def __init__(self):
        self.lines = []
        self.align = 'left'
        self.bold = False
        self.double = False

    def line(self, text=''):
        # The printer breaks the line at a newline inside the text (item notes
        # come from a textarea), so each part is a line with the current style.
        for part in _cp850(text).split('\n'):
            self.lines.append({'text': part, 'bold': self.bold,
                               'double': self.double, 'align': self.align})

    def feed(self, n):
        for _ in range(n):
            self.lines.append({'text': '', 'bold': self.bold,
                               'double': self.double, 'align': self.align})

    def divider(self, char='-'):
        self.line(char * CHARS)

    def two_col(self, left, right, width=CHARS):
        right = str(right)
        left = str(left)
        left = left[: width - len(right) - 1]
        spaces = width - len(left) - len(right)
        self.line(left + ' ' * max(1, spaces) + right)

    def left_line(self, text, width=CHARS):
        self.line(text[:width].ljust(width))

    def wrap_lines(self, text, width=CHARS, indent=''):
        words = text.split(', ')
        current = ''
        out = []
        for word in words:
            candidate = current + (', ' if current else '') + word
            if len(candidate) > width and current:
                out.append(current[:width])
                current = indent + word
            else:
                current = candidate
        if current:
            out.append(current[:width])
        if not out:
            out = [text[:width]]
        for o in out:
            self.line(o)

    def three_col(self, c1, c2, c3, width=CHARS):
        c1, c2, c3 = str(c1), str(c2), str(c3)
        w1 = max(len(c1), 4)
        w3 = max(len(c3), 6)
        w2 = width - w1 - w3
        self.line((c1.ljust(w1) + c2.center(max(w2, 1)) + c3.rjust(w3))[:width])

    def box_line(self, text, width=CHARS):
        # Box characters are CP850 0xDA 0xC4 0xBF 0xB3 0xC0 0xD9. The printer
        # bolds only the middle text; a line carries one style, so the whole
        # middle row takes the style it starts with (as the drift test reads it).
        inner = width - 2
        self.line('┌' + '─' * inner + '┐')
        self.line('│' + ' ' * inner + '│')
        self.line('│' + text.center(inner)[:inner] + '│')
        self.line('│' + ' ' * inner + '│')
        self.line('└' + '─' * inner + '┘')


def render(payload, *, unpaid=False, reprint=False, venue_name=DEFAULT_VENUE_NAME):
    """The receipt as styled lines: [{'text', 'bold', 'double', 'align'}]."""
    data = payload
    ticket_id = (data.get('id') or '')[-6:].upper()
    resource = data.get('resource_code') or ''
    date_str = fmt_date(data.get('closed_at') or data.get('opened_at') or '')

    items = [i for i in (data.get('line_items') or []) if i.get('status') != 'VOIDED']
    grouped = _group_line_items(items)

    sub = data.get('subtotal_cents', 0) or 0
    disc = data.get('discount_cents', 0) or 0
    disc_pct = data.get('manual_discount_pct', 0) or 0
    pool_c = data.get('pool_time_cents', 0) or 0
    tip = data.get('tip_cents', 0) or 0
    live_total = sub + pool_c - disc
    grand_total = live_total + tip

    o = _Out()

    # Header
    o.align = 'center'
    o.bold = True
    o.double = True
    for vline in _wrap_venue(venue_name):
        o.line(vline)
    o.double = False
    o.bold = False
    o.line('Pool - Food - Drinks')
    if reprint:
        o.line('--- REIMPRESION ---')
    o.divider('.')
    o.line(f'#{ticket_id}')
    o.divider('.')
    o.align = 'left'

    # Ticket info
    if resource:
        o.left_line(f'Table: {resource}')
    o.left_line(f'Date:  {date_str}')
    o.divider('.')

    # Items
    o.align = 'center'
    o.line('ITEMS')
    o.align = 'left'
    o.divider('.')

    for g in grouped:
        variants = g['variants']
        base_price = g['unit_price_cents']
        line_total = sum(
            v['quantity'] * (base_price + sum(m.get('price_cents', 0) for m in v['modifiers']))
            for v in variants
        )
        o.two_col(f'{g["quantity"]}x {g["name"]}', fmt_cents(line_total))
        multi = len(variants) > 1
        for v in variants:
            if multi:
                mod_names = [m.get('name', '') for m in v['modifiers'] if m.get('name', '')]
                label = ', '.join(mod_names)
            else:
                label = ', '.join(
                    f'{mc["name"]} x{mc["count"]}' if mc['count'] > 1 else mc['name']
                    for mc in _group_modifiers(v['modifiers'], v['quantity'])
                )
            if v.get('notes'):
                label = (label + ' ' if label else '') + f'({v["notes"]})'
            if label:
                prefix = f'  {v["quantity"]}x ' if multi else '  + '
                o.wrap_lines(prefix + label, CHARS, '    ')
        for pname, pcents in sorted(g.get('promotions', {}).items(),
                                    key=lambda kv: (-kv[1], kv[0])):
            o.two_col(f'  {pname}', f'-{fmt_cents(pcents)}')
        o.line('')  # breathing room between items

    # Timer sessions
    timer_sessions = [s for s in (data.get('timer_sessions') or [])
                      if (s.get('charge_cents') or 0) > 0 or (not s.get('end_time') and s.get('start_time'))]
    for s in timer_sessions:
        charge = s.get('charge_cents', 0) or 0
        dur = s.get('duration_seconds', 0) or 0
        mode = (s.get('billing_mode') or '').replace('_', ' ')
        rc = s.get('resource_code') or ''
        live = ' ACTIVO' if not s.get('end_time') else ''
        rc_lbl = f'({rc})' if rc else ''
        label = f'Pool Time {rc_lbl}'.strip()
        o.two_col(label, fmt_cents(charge))
        o.left_line(f'  {fmt_dur(dur)} - {mode}{live}')
        o.line('')

    # Totals
    o.divider('-')
    if sub > 0:
        o.two_col('Subtotal', fmt_cents(sub))
    if disc > 0:
        pct_str = f' ({disc_pct}%)' if disc_pct else ''
        o.two_col(f'Descuento{pct_str}', f'-{fmt_cents(disc)}')
        for promo in applied_promotions(data):
            o.two_col(f'  * {promo.get("name") or "Promocion"}',
                      f'-{fmt_cents(promo.get("discount_cents") or 0)}')
    if pool_c > 0:
        o.two_col('Pool Time', fmt_cents(pool_c))
    if tip > 0:
        o.two_col('Propina', fmt_cents(tip))
    o.bold = True
    o.two_col('TOTAL', fmt_cents(grand_total))
    o.bold = False
    o.divider('.')

    # Payment / unpaid
    if unpaid:
        o.align = 'center'
        o.bold = True
        o.line('SUGERENCIA DE PROPINA')
        o.bold = False
        o.align = 'left'
        o.divider('.')
        o.three_col('%', 'Propina', 'Total')
        o.divider('.')
        for p in [10, 15, 18, 20]:
            tip_amt = round(live_total * p / 100)
            o.three_col(f'{p}%', fmt_cents(tip_amt), fmt_cents(live_total + tip_amt))
            o.divider('.')
        o.box_line('! CUENTA NO PAGADA !')
    else:
        pt = data.get('payment_type') or ''
        pt2 = data.get('payment_type_2') or None
        tc = data.get('tendered_cents') or 0
        tc2 = data.get('tendered_cents_2') or 0
        chg = data.get('change_due') or max(0, tc - live_total)
        if pt2:
            cash = tc if pt == 'CASH' else tc2
            card = tc2 if pt == 'CASH' else tc
            o.two_col('Efectivo:', fmt_cents(cash))
            o.two_col('Tarjeta:', fmt_cents(card))
        elif pt == 'CASH' and tc > 0:
            o.two_col('Recibido:', fmt_cents(tc))
            if chg > 0:
                o.two_col('Cambio:', fmt_cents(chg))
        elif pt == 'EXTERNAL':
            o.left_line('Pagado externamente')
        if pt:
            o.align = 'center'
            o.bold = True
            o.line(f'[ {pt} ]')
            o.bold = False
            o.align = 'left'

    # Footer
    o.divider('.')
    o.align = 'center'
    o.line('Thank you for visiting!')
    o.line('Come back soon')
    o.align = 'left'
    o.feed(3)
    return o.lines
