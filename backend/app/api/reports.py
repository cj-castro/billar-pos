import csv
import json
import io
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo
from flask import Blueprint, request, jsonify, Response
from flask_jwt_extended import jwt_required, get_jwt
from app.extensions import db
from app.config import Config
from sqlalchemy import text

# The bar's timezone, from venue settings (batch D1). Call bar_tz() at use
# time -- the owner can change it in Ajustes without a restart.
from app.services.venue_svc import bar_tz  # noqa: E402

reports_bp = Blueprint('reports', __name__)


def _int(v):
    """Convert numeric DB values (int, Decimal, None) to plain int."""
    if v is None:
        return 0
    return int(v)


def require_manager():
    claims = get_jwt()
    if claims.get('role') not in ('MANAGER', 'ADMIN'):
        return jsonify({'error': 'FORBIDDEN'}), 403
    return None


def parse_dates():
    """Parse `from`/`to` query args. Naive ISO strings are interpreted in
    the bar's local timezone (venue settings, venue_svc.bar_tz()) and
    converted to UTC before comparison. This makes "2026-04-26T00:00:00"
    mean midnight in Mexico, not midnight UTC, so a ticket closed at 8pm
    Mexico time on Apr 26 lands in the Apr 26 report as expected.

    If a `to` value has no time component (date-only YYYY-MM-DD), we expand
    it to end-of-day-23:59:59.999999 in local time so BETWEEN covers the
    whole day cleanly.
    """
    from_str = request.args.get('from')
    to_str = request.args.get('to')

    def _parse(s, end_of_day=False):
        if not s:
            return None
        if len(s) <= 10:
            # Date-only "YYYY-MM-DD" = a BUSINESS day: from its closing-hour
            # cutoff to the next day's (venue settings; 00:00 = calendar day).
            from app.services.venue_svc import business_day_bounds
            start, end = business_day_bounds(datetime.fromisoformat(s).date())
            return (end - timedelta(microseconds=1)) if end_of_day else start
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=bar_tz())     # explicit times are bar-local clock times
        return dt.astimezone(timezone.utc)

    from_dt = _parse(from_str) or datetime(2000, 1, 1, tzinfo=timezone.utc)
    to_dt = _parse(to_str, end_of_day=True) or datetime.now(timezone.utc)
    return from_dt, to_dt


@reports_bp.route('/sales', methods=['GET'])
@jwt_required()
def sales_report():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()

    # Pre-aggregate promotion discounts per line item before joining. A line
    # item with N promotions used to produce N rows in the join, multiplying
    # SUM(quantity) and SUM(quantity*price) by N. The subquery collapses
    # promotions to one row per line item, leaving qty/gross unaffected.
    sql = text("""
        SELECT
            COALESCE(mi.id, 'deleted')             AS item_id,
            COALESCE(mi.name, tli.item_name)       AS item_name,
            COALESCE(mc.name, '—')                 AS category,
            COALESCE(mc.routing, tli.routing_dest) AS routing,
            SUM(tli.quantity)                              AS units_sold,
            SUM(tli.quantity * tli.unit_price_cents)       AS gross_cents,
            COALESCE(SUM(promo.discount_cents), 0)         AS discounts_cents
        FROM ticket_line_items tli
        JOIN tickets t ON tli.ticket_id = t.id
        LEFT JOIN menu_items mi ON tli.menu_item_id = mi.id
        LEFT JOIN menu_categories mc ON mi.category_id = mc.id
        LEFT JOIN (
            SELECT line_item_id, SUM(discount_cents) AS discount_cents
            FROM line_item_promotions
            GROUP BY line_item_id
        ) promo ON promo.line_item_id = tli.id
        WHERE t.status = 'CLOSED'
          AND t.closed_at BETWEEN :from_dt AND :to_dt
          AND tli.status != 'VOIDED'
        GROUP BY mi.id, COALESCE(mi.name, tli.item_name), mc.name, COALESCE(mc.routing, tli.routing_dest)
        ORDER BY gross_cents DESC
    """)
    rows = db.session.execute(sql, {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    return jsonify([dict(r) for r in rows])


@reports_bp.route('/pool-time', methods=['GET'])
@jwt_required()
def pool_time_report():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()

    sql = text("""
        SELECT
            r.code as table_code,
            COUNT(pts.id) as sessions,
            SUM(pts.duration_seconds) as total_seconds,
            SUM(pts.charge_cents) as revenue_cents
        FROM pool_timer_sessions pts
        JOIN resources r ON pts.resource_id = r.id
        JOIN tickets t ON pts.ticket_id = t.id
        WHERE t.status = 'CLOSED'
          AND t.closed_at BETWEEN :from_dt AND :to_dt
        GROUP BY r.code
        ORDER BY revenue_cents DESC
    """)
    rows = db.session.execute(sql, {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    return jsonify([{
        'table_code': r['table_code'],
        'sessions': int(r['sessions'] or 0),
        'total_seconds': _int(r['total_seconds']),
        'revenue_cents': _int(r['revenue_cents']),
    } for r in rows])


@reports_bp.route('/promotions', methods=['GET'])
@jwt_required()
def promotions_report():
    """Promotional sales per promotion over the period.

    tickets_count      distinct closed tickets that used the promotion
    units_discounted   units on the discounted line items
    gross_cents        list price of those line items before the promotion
    discount_cents     amount given away by the promotion
    net_cents          gross_cents - discount_cents
    """
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()

    sql = text("""
        SELECT
            p.id                                        AS promotion_id,
            p.name                                      AS promotion_name,
            p.promo_type                                AS promo_type,
            COUNT(DISTINCT lip.ticket_id)               AS tickets_count,
            COUNT(lip.id)                               AS applications,
            COALESCE(SUM(tli.quantity), 0)              AS units_discounted,
            COALESCE(SUM(tli.quantity * tli.unit_price_cents), 0) AS gross_cents,
            COALESCE(SUM(lip.discount_cents), 0)        AS discount_cents
        FROM line_item_promotions lip
        JOIN promotions p ON p.id = lip.promotion_id
        JOIN tickets t ON t.id = lip.ticket_id
        LEFT JOIN ticket_line_items tli
               ON tli.id = lip.line_item_id AND tli.status != 'VOIDED'
        WHERE t.status = 'CLOSED'
          AND t.closed_at BETWEEN :from_dt AND :to_dt
        GROUP BY p.id, p.name, p.promo_type
        ORDER BY discount_cents DESC
    """)
    rows = db.session.execute(sql, {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    out = [{
        'promotion_id': r['promotion_id'],
        'promotion_name': r['promotion_name'],
        'promo_type': r['promo_type'],
        'tickets_count': int(r['tickets_count'] or 0),
        'applications': int(r['applications'] or 0),
        'units_discounted': _int(r['units_discounted']),
        'gross_cents': _int(r['gross_cents']),
        'discount_cents': _int(r['discount_cents']),
        'net_cents': _int(r['gross_cents']) - _int(r['discount_cents']),
    } for r in rows]

    # Loyalty rewards (frequenteasy) on the same closed tickets. CONSUMED and
    # REVIEW count (a REVIEW redemption keeps its discount on the closed bill);
    # RELEASED does not. See loyalty_svc.loyalty_given.
    from app.services.loyalty_svc import loyalty_given
    g = loyalty_given(from_dt, to_dt)
    if g['tickets']:
        out.append({
            'promotion_id': 'loyalty',  # a fixed key: the report page uses it as a row key
            'promotion_name': 'Recompensas de lealtad',
            'promo_type': 'LOYALTY',
            'tickets_count': g['tickets'],
            'applications': g['tickets'],
            'units_discounted': 0,
            'gross_cents': g['cents'],
            'discount_cents': g['cents'],
            'net_cents': 0,
        })
        out.sort(key=lambda x: x['discount_cents'], reverse=True)
    return jsonify(out)


@reports_bp.route('/payments', methods=['GET'])
@jwt_required()
def payments_report():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()

    # Per-method totals come from v_bola8_pagos_desglosados, the ONE place that
    # splits a ticket across payment methods (the drawer view and the daily
    # email use it too). The old inline version took tendered_cents as the
    # sale on split tickets -- but tendered includes the tip, so methods summed
    # to more than revenue (+$3,606 in July 2026) and ignored tip_source.
    # A leg with monto 0 is "tip collected on the other method" (e.g. a cash tip
    # on a card payment): it adds to that method's tips, not its ticket count.
    sql = text("""
        WITH legs AS (
            SELECT ticket_id, metodo_pago, monto_cents, propina_cents, es_split
            FROM v_bola8_pagos_desglosados
            WHERE closed_at BETWEEN :from_dt AND :to_dt
        ),
        totals AS (
            SELECT COUNT(DISTINCT ticket_id)                         AS unique_tickets,
                   COUNT(DISTINCT ticket_id) FILTER (WHERE es_split) AS split_tickets
            FROM legs
        )
        SELECT
            l.metodo_pago                                            AS payment_type,
            COUNT(*) FILTER (WHERE l.monto_cents > 0)                AS ticket_count,
            SUM(l.monto_cents)                                       AS total_cents,
            SUM(l.propina_cents)                                     AS tips_cents,
            COUNT(*) FILTER (WHERE l.es_split AND l.monto_cents > 0) AS split_count,
            t.unique_tickets,
            t.split_tickets
        FROM legs l, totals t
        GROUP BY l.metodo_pago, t.unique_tickets, t.split_tickets
        ORDER BY l.metodo_pago
    """)
    rows = db.session.execute(sql, {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    return jsonify([{
        'payment_type': r['payment_type'],
        'ticket_count': int(r['ticket_count'] or 0),
        'total_cents': int(r['total_cents'] or 0),
        'tips_cents': int(r['tips_cents'] or 0),
        'split_count': int(r['split_count'] or 0),
        'unique_tickets': int(r['unique_tickets'] or 0),
        'split_tickets': int(r['split_tickets'] or 0),
    } for r in rows])


@reports_bp.route('/modifiers', methods=['GET'])
@jwt_required()
def modifiers_report():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()

    sql = text("""
        SELECT
            m.name as modifier_name,
            mg.name as group_name,
            SUM(tli.quantity) as usage_count
        FROM line_item_modifiers lim
        JOIN modifiers m ON lim.modifier_id = m.id
        JOIN modifier_groups mg ON m.modifier_group_id = mg.id
        JOIN ticket_line_items tli ON lim.line_item_id = tli.id
        JOIN tickets t ON tli.ticket_id = t.id
        WHERE t.status = 'CLOSED'
          AND t.closed_at BETWEEN :from_dt AND :to_dt
          AND tli.status != 'VOIDED'
        GROUP BY m.name, mg.name
        ORDER BY usage_count DESC
    """)
    rows = db.session.execute(sql, {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    return jsonify([dict(r) for r in rows])


@reports_bp.route('/staff', methods=['GET'])
@jwt_required()
def staff_report():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()

    # Pre-aggregate opened/closed counts and sums per user in independent
    # subqueries, then LEFT JOIN to users. Joining `tickets` twice in the
    # outer FROM (once for opened, once for closed) creates a Cartesian
    # product: every closed-ticket sum gets multiplied by the user's
    # opened-ticket count. The subquery shape eliminates that.
    sql = text("""
        SELECT
            u.id   AS user_id,
            u.name AS staff_name,
            u.role AS role,
            COALESCE(opened.cnt, 0)         AS tickets_opened,
            COALESCE(closed.cnt, 0)         AS tickets_closed,
            COALESCE(closed.total_sales, 0) AS total_sales_cents,
            COALESCE(closed.total_tips,  0) AS total_tips_cents,
            COALESCE(closed.cash_sales,  0) AS cash_sales_cents,
            COALESCE(closed.card_sales,  0) AS card_sales_cents
        FROM users u
        LEFT JOIN (
            SELECT opened_by, COUNT(DISTINCT id) AS cnt
            FROM tickets
            WHERE opened_at BETWEEN :from_dt AND :to_dt
            GROUP BY opened_by
        ) opened ON opened.opened_by = u.id
        LEFT JOIN (
            SELECT
                opened_by,
                COUNT(DISTINCT id)  AS cnt,
                SUM(total_cents)    AS total_sales,
                SUM(tip_cents)      AS total_tips,
                -- Cash / card per ticket from v_bola8_pagos_desglosados (sales only,
                -- tips excluded). tendered_cents includes the tip, so using it on
                -- split tickets counted tips as sales.
                SUM(COALESCE(pl.cash_cents, 0)) AS cash_sales,
                SUM(COALESCE(pl.card_cents, 0)) AS card_sales
            FROM tickets
            LEFT JOIN (
                SELECT ticket_id,
                       SUM(CASE WHEN metodo_pago = 'CASH' THEN monto_cents ELSE 0 END) AS cash_cents,
                       SUM(CASE WHEN metodo_pago = 'CARD' THEN monto_cents ELSE 0 END) AS card_cents
                FROM v_bola8_pagos_desglosados
                GROUP BY ticket_id
            ) pl ON pl.ticket_id = tickets.id
            WHERE status = 'CLOSED'
              AND closed_at BETWEEN :from_dt AND :to_dt
            GROUP BY opened_by
        ) closed ON closed.opened_by = u.id
        WHERE u.is_active = TRUE
          AND (COALESCE(opened.cnt, 0) > 0 OR COALESCE(closed.cnt, 0) > 0)
        ORDER BY closed.total_sales DESC NULLS LAST
    """)
    rows = db.session.execute(sql, {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    return jsonify([{
        'user_id': r['user_id'],
        'staff_name': r['staff_name'],
        'role': r['role'],
        'tickets_opened': int(r['tickets_opened'] or 0),
        'tickets_closed': int(r['tickets_closed'] or 0),
        'total_sales_cents': _int(r['total_sales_cents']),
        'total_tips_cents': _int(r['total_tips_cents']),
        'cash_sales_cents': _int(r['cash_sales_cents']),
        'card_sales_cents': _int(r['card_sales_cents']),
    } for r in rows])


@reports_bp.route('/voids', methods=['GET'])
@jwt_required()
def voids_report():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()

    sql = text("""
        SELECT
            t.id                            AS ticket_id,
            r.code                          AS table_code,
            COALESCE(mi.name, tli.item_name)        AS item_name,
            mc.name                         AS category,
            tli.quantity,
            tli.unit_price_cents,
            tli.void_reason                 AS reason,
            tli.void_disposition            AS disposition,   -- RETURNED/WASTED/NONE; NULL = before 048
            (SELECT ROUND(COALESCE(SUM(-m.quantity_delta * m.unit_cost_cents), 0))::bigint
               FROM inventory_movements m
              WHERE m.reference_id = tli.id AND m.event_type = 'WASTE') AS waste_cost_cents,
            tli.voided_at,
            voider.name                     AS voided_by,
            opener.name                     AS ticket_opened_by
        FROM ticket_line_items tli
        JOIN tickets t             ON tli.ticket_id = t.id
        LEFT JOIN resources r      ON r.id = t.resource_id
        LEFT JOIN menu_items mi    ON mi.id = tli.menu_item_id
        LEFT JOIN menu_categories mc ON mc.id = mi.category_id
        LEFT JOIN users voider     ON voider.id = tli.voided_by
        LEFT JOIN users opener     ON opener.id = t.opened_by
        WHERE tli.status = 'VOIDED'
          AND tli.voided_at BETWEEN :from_dt AND :to_dt
        ORDER BY tli.voided_at DESC
    """)
    rows = db.session.execute(sql, {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    return jsonify([dict(r) for r in rows])


@reports_bp.route('/peak-hours', methods=['GET'])
@jwt_required()
def peak_hours_report():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()
    # Revenue lands in the hour it was generated -- items when ORDERED, pool time
    # when the table STARTED -- not when the tab was paid (median tab ~107 min,
    # so close-time bucketing pushed every peak late). Tips are given at payment,
    # so they stay on the close hour. Tickets = tabs with activity that hour.
    sql = text("""
        WITH closed AS (
            SELECT id, closed_at, COALESCE(tip_cents, 0) AS tip_cents
            FROM tickets
            WHERE status = 'CLOSED' AND closed_at BETWEEN :from_dt AND :to_dt
        ),
        activity AS (
            SELECT EXTRACT(HOUR FROM COALESCE(li.sent_at, c.closed_at)
                                     AT TIME ZONE fn_bar_tz())::int AS hour,
                   v.ticket_id, v.net_sales_cents AS cents
            FROM v_bola8_lineas_venta v
            JOIN closed c ON c.id = v.ticket_id
            LEFT JOIN ticket_line_items li ON li.id = v.line_item_id
            UNION ALL
            SELECT EXTRACT(HOUR FROM ps.start_time AT TIME ZONE fn_bar_tz())::int,
                   ps.ticket_id, COALESCE(ps.charge_cents, 0)
            FROM pool_timer_sessions ps
            JOIN closed c ON c.id = ps.ticket_id
            WHERE COALESCE(ps.status, '') <> 'CANCELLED'
        ),
        tips AS (
            SELECT EXTRACT(HOUR FROM closed_at AT TIME ZONE fn_bar_tz())::int AS hour,
                   SUM(tip_cents) AS tips_cents
            FROM closed GROUP BY 1
        ),
        hours AS (
            SELECT hour, COUNT(DISTINCT ticket_id) AS ticket_count, SUM(cents) AS revenue_cents
            FROM activity GROUP BY 1
        )
        SELECT COALESCE(h.hour, t.hour) AS hour,
               COALESCE(h.ticket_count, 0) AS ticket_count,
               COALESCE(h.revenue_cents, 0) AS revenue_cents,
               COALESCE(t.tips_cents, 0) AS tips_cents,
               CASE WHEN COALESCE(h.ticket_count, 0) > 0
                    THEN ROUND(h.revenue_cents::numeric / h.ticket_count) END AS avg_ticket_cents
        FROM hours h FULL JOIN tips t ON t.hour = h.hour
        ORDER BY 1
    """)
    rows = db.session.execute(sql, {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    return jsonify([{
        'hour': int(r['hour']),
        'ticket_count': int(r['ticket_count'] or 0),
        'revenue_cents': _int(r['revenue_cents']),
        'tips_cents': _int(r['tips_cents']),
        'avg_ticket_cents': _int(r['avg_ticket_cents']),
    } for r in rows])


@reports_bp.route('/inventory-deletions', methods=['GET'])
@jwt_required()
def inventory_deletions_report():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()
    from app.models.audit import AuditLog
    from app.models.user import User

    rows = (
        AuditLog.query
        .filter(
            # Items with sales history are now retired via soft-delete
            # (INVENTORY_ITEM_DEACTIVATED) so their movement/COGS ledger
            # survives. Both actions belong in this report.
            AuditLog.action.in_(('INVENTORY_ITEM_DELETED',
                                 'INVENTORY_ITEM_DEACTIVATED')),
            AuditLog.created_at >= from_dt,
            AuditLog.created_at <= to_dt,
        )
        .order_by(AuditLog.created_at.desc())
        .all()
    )

    result = []
    for r in rows:
        snap = r.before_state or {}
        result.append({
            'deleted_at': r.created_at.isoformat() if r.created_at else None,
            'deleted_by': r.user.username if r.user else '—',
            'item_name': snap.get('name', '—'),
            'item_category': snap.get('category', '—'),
            'item_unit': snap.get('unit', '—'),
            'last_quantity': snap.get('quantity', 0),
            'reason': r.reason or '—',
            'entity_id': r.entity_id,
            'soft_deleted': r.action == 'INVENTORY_ITEM_DEACTIVATED',
        })
    return jsonify(result)


@reports_bp.route('/menu-deletions', methods=['GET'])
@jwt_required()
def menu_deletions_report():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()
    from app.models.audit import AuditLog

    rows = (
        AuditLog.query
        .filter(
            AuditLog.action == 'MENU_ITEM_DELETED',
            AuditLog.created_at >= from_dt,
            AuditLog.created_at <= to_dt,
        )
        .order_by(AuditLog.created_at.desc())
        .all()
    )

    result = []
    for r in rows:
        snap = r.before_state or {}
        result.append({
            'deleted_at': r.created_at.isoformat() if r.created_at else None,
            'deleted_by': r.user.username if r.user else '—',
            'item_name': snap.get('name', '—'),
            'category': snap.get('category', '—'),
            'price_cents': snap.get('price_cents', 0),
            'reason': r.reason or '—',
            'entity_id': r.entity_id,
        })
    return jsonify(result)


@reports_bp.route('/charts-data', methods=['GET'])
@jwt_required()
def charts_data():
    err = require_manager()
    if err: return err
    from_dt, to_dt = parse_dates()

    # Daily revenue (food+drinks net of discounts, pool time, total).
    # Pre-aggregate line items and pool sessions independently before joining
    # to avoid the Cartesian product that occurs when both are joined to tickets
    # in the same FROM clause (each pool session row multiplied by line-item count).
    daily_sql = text("""
        SELECT
            fn_bar_date(t.closed_at) AS day,
            COALESCE(SUM(items.items_net_cents), 0)               AS items_net_cents,
            COALESCE(SUM(pool.pool_cents), 0)                     AS pool_cents
        FROM tickets t
        LEFT JOIN (
            SELECT
                tli.ticket_id,
                SUM(tli.quantity * tli.unit_price_cents) FILTER (WHERE tli.status != 'VOIDED')
                    - COALESCE(SUM(lip.discount_cents), 0) AS items_net_cents
            FROM ticket_line_items tli
            LEFT JOIN (
                SELECT line_item_id, SUM(discount_cents) AS discount_cents
                FROM line_item_promotions
                GROUP BY line_item_id
            ) lip ON lip.line_item_id = tli.id
            GROUP BY tli.ticket_id
        ) items ON items.ticket_id = t.id
        LEFT JOIN (
            SELECT ticket_id, SUM(charge_cents) AS pool_cents
            FROM pool_timer_sessions
            GROUP BY ticket_id
        ) pool ON pool.ticket_id = t.id
        WHERE t.status = 'CLOSED'
          AND t.closed_at BETWEEN :from_dt AND :to_dt
        GROUP BY day
        ORDER BY day
    """)

    # Top 15 products by units sold
    top_sql = text("""
        SELECT
            COALESCE(mi.name, tli.item_name) AS item_name,
            COALESCE(mc.name, '—')           AS category,
            SUM(tli.quantity) AS units_sold,
            SUM(tli.quantity * tli.unit_price_cents) AS gross_cents
        FROM ticket_line_items tli
        JOIN tickets t ON tli.ticket_id = t.id
        LEFT JOIN menu_items mi ON tli.menu_item_id = mi.id
        LEFT JOIN menu_categories mc ON mi.category_id = mc.id
        WHERE t.status = 'CLOSED'
          AND t.closed_at BETWEEN :from_dt AND :to_dt
          AND tli.status != 'VOIDED'
        GROUP BY COALESCE(mi.name, tli.item_name), mc.name
        ORDER BY units_sold DESC
        LIMIT 15
    """)

    # Revenue by category
    cat_sql = text("""
        SELECT
            COALESCE(mc.name, '—') AS category,
            SUM(tli.quantity * tli.unit_price_cents) AS gross_cents
        FROM ticket_line_items tli
        JOIN tickets t ON tli.ticket_id = t.id
        LEFT JOIN menu_items mi ON tli.menu_item_id = mi.id
        LEFT JOIN menu_categories mc ON mi.category_id = mc.id
        WHERE t.status = 'CLOSED'
          AND t.closed_at BETWEEN :from_dt AND :to_dt
          AND tli.status != 'VOIDED'
        GROUP BY mc.name
        ORDER BY gross_cents DESC
    """)

    daily_rows = db.session.execute(daily_sql, {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    top_rows   = db.session.execute(top_sql,   {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()
    cat_rows   = db.session.execute(cat_sql,   {'from_dt': from_dt, 'to_dt': to_dt}).mappings().all()

    def fmt_day(r):
        day = r['day']
        return str(day) if day else '—'

    return jsonify({
        'daily_revenue': [
            {
                'day': fmt_day(r),
                'items_net': round(r['items_net_cents'] / 100, 2),
                'pool': round(r['pool_cents'] / 100, 2),
                'total': round((r['items_net_cents'] + r['pool_cents']) / 100, 2),
            }
            for r in daily_rows
        ],
        'top_products': [
            {
                'item_name': r['item_name'],
                'category': r['category'],
                'units_sold': int(r['units_sold']),
                'gross': round(r['gross_cents'] / 100, 2),
            }
            for r in top_rows
        ],
        'by_category': [
            {
                'category': r['category'],
                'gross': round(r['gross_cents'] / 100, 2),
            }
            for r in cat_rows
        ],
    })


@reports_bp.route('/export', methods=['GET'])
@jwt_required()
def export_report():
    """CSV/JSON export of any tabular report on the Reports page.

    `type` is the TAB id the frontend sends. It used to accept only five names
    -- and not the frontend's own 'pool' -- so most tabs downloaded an empty
    file. Nested values (dicts/lists inside a row) are written as JSON text so
    every report fits a flat CSV.
    """
    err = require_manager()
    if err: return err

    exporters = {
        'sales':          sales_report,
        'pool':           pool_time_report,
        'pool-time':      pool_time_report,
        'payments':       payments_report,
        'staff':          staff_report,
        'voids':          voids_report,
        'modifiers':      modifiers_report,
        'peak-hours':     peak_hours_report,
        'menu-deletions': menu_deletions_report,
        'inv-deletions':  inventory_deletions_report,
        'promotions':     promotions_report,
    }
    report_type = request.args.get('type', 'sales')
    fmt = request.args.get('format', 'csv')
    fn = exporters.get(report_type)
    if fn is None:
        return jsonify({'error': 'NOT_EXPORTABLE',
                        'message': f"'{report_type}' no tiene una tabla exportable"}), 422

    resp = fn()
    if isinstance(resp, tuple):            # (response, status) from an error path
        return resp
    data = resp.get_json()
    # Some reports return {"rows": [...], ...}: export the first list found.
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), [data])

    if fmt == 'json':
        return jsonify(data)

    def _cell(v):
        return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v

    output = io.StringIO()
    if data:
        fields = list(dict.fromkeys(k for row in data for k in row.keys()))
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerows({k: _cell(row.get(k)) for k in fields} for row in data)
    today = datetime.now(bar_tz()).strftime('%Y%m%d')
    # BOM so Excel opens accented Spanish text correctly.
    return Response(
        '\ufeff' + output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename={report_type}_{today}.csv'}
    )
