# Delivery apps: Uber Eats next to Rappi, with the app's ticket total

Status: approved by CJ 2026-11-28. Web + backend only; never `mobile/`.

## Why

Bola 8 sells through Rappi and is adding Uber Eats. CJ wants to see the sales of
each app on its own, keep inventory going down for every app order, and record
what the app actually charged. The apps' prices are HIGHER than the bar menu,
and today the POS only stores the order at menu prices, so the real app sale
is not recorded anywhere.

## What exists today

- "🛵 Orden Rappi" on the floor map opens a `DELIVERY` ticket with a required
  order number (`tickets.rappi_order_id`) and an optional customer name.
- Items are rung up from the normal menu at menu prices. Inventory goes down and
  item costs are recorded like any sale (checked on the bar copy: 24 closed
  Rappi orders, 71 stock deductions, $5,652 at menu prices since May).
- "Cerrar Rappi (ya pagado)" closes it with `payment_type = 'EXTERNAL'`, no tip.
- Reports count it in total sales; Analytics → Caja shows one grey "Externo"
  bar. Nothing tells one app from another.
- The mobile app (Girish's) can also open delivery orders and closes them with
  `payment_type EXTERNAL`; it will not send any new field.

## Goals

1. An "Orden Uber Eats" button that works like "Orden Rappi".
2. Every app order records which app it came from.
3. When an app order is closed on the web, Rappi and Uber Eats alike, the staff
   types the total printed on the app's ticket; the web does not let them close
   without it (CJ: "be sure that we capture price on rappi too").
4. The owner sees, per app and per period: number of orders, sales at menu
   prices, app ticket totals, and the difference.
5. Inventory and item costs keep working exactly as now.

## Non-goals

- Separate app price lists or a fixed markup per app (approaches B and C).
- Commission or payout tracking (what the app deposits later).
- Pulling orders from the Rappi or Uber Eats systems.
- Changes to the mobile app.

## Approaches

- **A. Type the app's total at close (chosen by CJ).** Exact, one number per
  order, a few seconds of staff time.
- B. A price list per app on every menu item. Rejected: two more price lists to
  keep in step with the apps by hand; when one drifts the totals are silently
  wrong.
- C. A fixed percentage per app. Rejected: the apps round their prices, so the
  number is always an estimate of the thing CJ wants to capture.

## Design

**Data (migration 059, high-risk area).**
- `tickets.delivery_app VARCHAR(20)` NULL, check `IN ('RAPPI','UBER_EATS')`.
  Backfill every existing `DELIVERY` ticket to `'RAPPI'`.
- `tickets.app_total_cents INTEGER` NULL, check `>= 0`. Money in integer cents.
- Keep `rappi_order_id` as the order number for both apps. Renaming it would
  break the mobile app and existing views. The UI calls it "número de orden".
- Check `backend/app/__init__.py` (init-db) does not re-create these columns
  differently; update it if it touches `tickets`.

**Opening an order.** `POST /tickets` with `ticket_type DELIVERY` accepts
`delivery_app` (`RAPPI` | `UBER_EATS`); missing means `RAPPI`, so the mobile app
keeps working. The order number stays required for both apps.

**Closing an order.** The `EXTERNAL` close accepts `app_total_cents`.
- Web: the close button asks "Total del ticket de la app" and will not send
  without a number > 0. If it is below the menu total or more than twice it, the
  web asks the staff to confirm (catches a missing or extra zero).
- Backend: the field is optional, because the mobile app does not send it.
  Orders closed without it are counted as "sin total de la app" in the report.
- A manager can add or fix the app total later on a closed order through the
  existing "✏️ Editar Pago (PIN)" (manager PIN + reason, audited): add
  `app_total_cents` to the editable fields. An edit that changes only the app total is audited but does
  not set `edited_after_close`, so it does not appear in the owner's "edited after
  close" list (CJ, 2026-11-30).

**Screens (es + en strings).**
- Floor map: "🛵 Orden Uber Eats" next to "Orden Rappi", same modal (order
  number required, name optional). Open-order cards say "UBER EATS" or "RAPPI".
- Ticket page: header shows the app and the order number; the close button says
  "Cerrar Uber Eats (ya pagado)" or "Cerrar Rappi (ya pagado)"; the closed
  summary shows the app and its ticket total.
- Analytics → Caja (owner only): a "Ventas por app" table with orders, sales at
  menu prices, app ticket totals, difference, and orders without an app total.

**Totals.** Day and period sales keep using menu prices, so item costs and
margins stay comparable with the bar's other sales. The app totals appear only
in the per-app table. (Claude's call; CJ can change it.)

## Tests (plain-script style, added to `ci_suite.txt`)

- Open Uber Eats and Rappi orders; old-style open with no `delivery_app` becomes
  Rappi.
- Close with an app total stores it; close without one (mobile style) still works.
- Edit-payment adds or fixes the app total, with PIN and reason, audited.
- The per-app report returns the right counts and sums, including orders without
  an app total; migration backfills old orders to Rappi.
- Inventory goes down for an Uber Eats order the same as for Rappi.

## For Girish (mobile, not in this work)

To match the web, the mobile app would need to send `delivery_app` when it opens
a delivery order, ask for `app_total_cents` when it closes one, and show the app
name on the order.
