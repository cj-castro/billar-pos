# Delivery Apps (Uber Eats + Rappi app totals) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add "Orden Uber Eats" next to "Orden Rappi", record which app each delivery order came from and the total printed on the app's ticket, and show sales per app in Analytics → Caja.

**Architecture:** Two new nullable columns on `tickets` (`delivery_app`, `app_total_cents`) via migration 059. The existing `DELIVERY` ticket flow (open → ring up from the menu → close as `EXTERNAL`) is unchanged apart from carrying those two fields; inventory and item costs are untouched. The per-app numbers are a new `por_app` block in the existing `GET /analytics/cash-flow` response.

**Tech Stack:** Flask + SQLAlchemy + PostgreSQL 15, React + TypeScript + Vite, react-i18next.

**Spec:** `docs/superpowers/specs/2026-11-28-delivery-apps-design.md`

## Global Constraints

- Web + backend only. Never change anything under `mobile/`.
- The mobile app keeps working unchanged: it opens `DELIVERY` tickets without `delivery_app` and closes them with `{payment_type: 'EXTERNAL', tip_cents: 0, expected_total_cents}` and no app total. Both must keep succeeding.
- App values are exactly `'RAPPI'` and `'UBER_EATS'`. Missing `delivery_app` on open means `'RAPPI'`.
- Money is integer cents. `app_total_cents` is `INTEGER`, `>= 0`.
- Keep `tickets.rappi_order_id` as the order number for both apps; do not rename it.
- The web requires an app total > 0 to close an app order, for Rappi AND Uber Eats. The backend accepts a close without it (mobile).
- Day/period sales stay at menu prices (`total_cents`); app totals appear only in the per-app table.
- UI strings go in both `frontend/src/i18n/es.ts` and `en.ts`. Spanish is primary.
- Tests are plain scripts (`python -m tests.<name>`, PASS/FAIL lines, non-zero exit on failure), run against a database whose name contains `scratch`, then listed in `backend/tests/ci_suite.txt`. No pytest.
- Migration and ticket close/payments are high-risk areas: the PR description must call them out.
- CJ commits. "Stage" steps mean `git add` only; never `git commit`/`push` unless CJ says so.
- Work on a new branch `feat/delivery-apps` from `main` in a worktree (the main checkout has uncommitted docs on `docs/bar-setup-rancher`; leave them alone).

## Review Focus

1. A mobile-style close (no `app_total_cents`, has `Idempotency-Key`) on a Rappi order must still close → test 2.6.
2. An `app_total_cents` sent on a non-`DELIVERY` ticket (cash/card close) must be rejected, not silently stored → test 2.7.
3. A typo'd or bad value (`'uber'`, `-5`, `'abc'`, `1.5` pesos as float) must return 422, never a 500 → tests 2.3, 2.8.
4. Editing a closed order: setting `app_total_cents` to `null` (clearing a wrong value) must work and be audited; editing it on a non-delivery ticket must be rejected → tests 2.10, 2.11.
5. The per-app report must ignore cancelled and open orders and count orders without an app total separately (not as $0 in the app total) → test 3.2.

---

### Task 1: Migration 059 and the Ticket model

**Files:**
- Create: `backend/migrations/sql/059_delivery_apps.sql`
- Modify: `backend/migrations/sql/manifest.txt` (append `059_delivery_apps`)
- Modify: `backend/app/models/ticket.py` (columns after `rappi_order_id`, `to_dict`)
- Create: `backend/tests/test_delivery_apps.py` (Task 1 section; Tasks 2–3 add sections)
- Modify: `backend/tests/ci_suite.txt` (append `test_delivery_apps`)

**Interfaces:**
- Produces: columns `tickets.delivery_app varchar(20) NULL` with constraint `tickets_delivery_app_check CHECK (delivery_app IN ('RAPPI','UBER_EATS'))`, and `tickets.app_total_cents integer NULL` with `tickets_app_total_cents_check CHECK (app_total_cents >= 0)`. Model attributes `Ticket.delivery_app`, `Ticket.app_total_cents`; `to_dict()` keys `'delivery_app'`, `'app_total_cents'`.

- [ ] **Step 1: Write the failing test** — `backend/tests/test_delivery_apps.py`, header/guard/`check()` copied from `tests/test_comps_staff.py` (refuses non-scratch DB). Section 1 checks:
  - `1.1` both columns exist (`information_schema.columns`), `app_total_cents` data_type `integer`.
  - `1.2` inserting a ticket with `delivery_app='UBER'` raises `IntegrityError` (roll back after).
  - `1.3` `app_total_cents = -1` raises `IntegrityError`.
  - `1.4` backfill: insert a `DELIVERY`/`CANCELLED` ticket with `delivery_app NULL`, run the migration file again through `db.engine.raw_connection()` (`cursor.execute(open(path).read())`, then `conn.commit()`), because the file has its own BEGIN/COMMIT; then that ticket's `delivery_app == 'RAPPI'`; a `TABLE` ticket's stays `NULL`.
  - `1.5` the migration is idempotent: running it a second time raises nothing.
  - `1.6` `Ticket.to_dict()` of a delivery ticket has keys `delivery_app` and `app_total_cents`.

- [ ] **Step 2: Run it to verify it fails**
  Run (fresh scratch DB per `scripts/ci/run_backend_tests.sh`): `cd backend && python -m tests.test_delivery_apps`
  Expected: `FAIL  1.1 ...`, non-zero exit.

- [ ] **Step 3: Write `059_delivery_apps.sql`** — same shape as `058_cash_counts.sql`: header comment (why, depends on 058, notes that `db.create_all()` may already have made the columns on a fresh install so everything is idempotent), `BEGIN;`, guard `IF NOT _applied('058')`, `ALTER TABLE tickets ADD COLUMN IF NOT EXISTS ...` for both, the two constraints added only if missing in `pg_constraint` (by name above), `UPDATE tickets SET delivery_app = 'RAPPI' WHERE ticket_type = 'DELIVERY' AND delivery_app IS NULL;`, `INSERT INTO schema_migrations (version, name, notes) VALUES ('059', 'delivery_apps', '...') ON CONFLICT (version) DO NOTHING;`, NOTICE, `COMMIT;`. Append `059_delivery_apps` to `manifest.txt`.

- [ ] **Step 4: Add the model columns** — in `Ticket`, after `rappi_order_id`: `delivery_app = db.Column(db.String(20))  # RAPPI, UBER_EATS (DELIVERY only, 059)` and `app_total_cents = db.Column(db.Integer)  # total on the app's ticket (059)`; add both keys to `to_dict()` next to `'rappi_order_id'`. Check `backend/app/__init__.py` STEP 21 area: it only adds columns with `IF NOT EXISTS`, so nothing to change unless it recreates a `tickets` constraint that conflicts — confirm and note in the report.

- [ ] **Step 5: Run the test and the money-column test**
  Run: `python -m tests.test_delivery_apps && python -m tests.test_money_columns && python -m tests.test_manifest_baseline`
  Expected: all PASS, exit 0.

- [ ] **Step 6: Stage** — `git add backend/migrations/sql/059_delivery_apps.sql backend/migrations/sql/manifest.txt backend/app/models/ticket.py backend/tests/test_delivery_apps.py backend/tests/ci_suite.txt`

---

### Task 2: Open, close and edit-payment carry the app and its total

**Files:**
- Modify: `backend/app/api/tickets.py` — `open_ticket()` (~line 207), `close_ticket()` (~line 1010), `_EDITABLE_PAYMENT_FIELDS` (~line 1445) and `edit_payment()` validation loop (~line 1488)
- Test: `backend/tests/test_delivery_apps.py` (section 2)

**Interfaces:**
- Consumes: Task 1 columns.
- Produces (HTTP):
  - `POST /api/v1/tickets` body may include `delivery_app: 'RAPPI'|'UBER_EATS'` (only meaningful with `ticket_type: 'DELIVERY'`); invalid → 422 `{'error': 'INVALID_DELIVERY_APP'}`. Missing → `'RAPPI'`. Non-DELIVERY tickets store `NULL`. Audit `TICKET_OPEN` `after` adds `delivery_app`.
  - `POST /api/v1/tickets/<id>/close` body may include `app_total_cents` (validated with the existing `_money()` helper → `INVALID_AMOUNT` 422). Only allowed when `payment_type == 'EXTERNAL'`; otherwise 422 `{'error': 'APP_TOTAL_DELIVERY_ONLY'}`. Stored on the ticket. `0` is rejected as `INVALID_AMOUNT` too (must be > 0 when sent).
  - `POST /api/v1/tickets/<id>/edit-payment` accepts `app_total_cents` (int > 0 or `null`); only on `DELIVERY` tickets, else 422 `{'error': 'APP_TOTAL_DELIVERY_ONLY'}`; non-int/≤0 → 422 `{'error': 'INVALID_AMOUNT'}`. Goes through the same before/after audit and `edited_after_close = True`.

- [ ] **Step 1: Write the failing tests** (section 2; open a cash session like `test_comps_staff.py`, use a menu item with stock so inventory can be checked):
  - `2.1` open `{ticket_type:'DELIVERY', rappi_order_id:'U-1', delivery_app:'UBER_EATS'}` → 201, `delivery_app == 'UBER_EATS'`.
  - `2.2` open `{ticket_type:'DELIVERY', rappi_order_id:'R-1'}` → 201, `delivery_app == 'RAPPI'`.
  - `2.3` open with `delivery_app:'uber'` → 422 `INVALID_DELIVERY_APP`.
  - `2.4` open `EXPRESS` → `delivery_app is None`.
  - `2.5` add one item to the Uber Eats order, send it; stock of that inventory item drops by the same amount as for a Rappi order with the same item; close `{payment_type:'EXTERNAL', tip_cents:0, app_total_cents:15900}` → 200, `app_total_cents == 15900`, `total_cents` unchanged (menu price).
  - `2.6` mobile-style close of the Rappi order: header `Idempotency-Key: k-259`, body `{payment_type:'EXTERNAL', tip_cents:0, expected_total_cents:<total>}` → 200, `app_total_cents is None`.
  - `2.7` CASH close of an `EXPRESS` ticket with `app_total_cents:500` → 422 `APP_TOTAL_DELIVERY_ONLY`, ticket still `OPEN`.
  - `2.8` EXTERNAL close with `app_total_cents:-5` → 422 `INVALID_AMOUNT`; with `'abc'` → 422; with `0` → 422; ticket still `OPEN`.
  - `2.9` edit-payment on the mobile-closed Rappi order `{pin, reason:'faltaba total', app_total_cents:12000}` → 200, stored, `edited_after_close`, one `TICKET_EDIT_PAYMENT` audit row whose `after` has `app_total_cents: 12000`.
  - `2.10` edit-payment `{..., app_total_cents: null}` → 200, value `None`, audited.
  - `2.11` edit-payment `app_total_cents:500` on a closed `EXPRESS` ticket → 422 `APP_TOTAL_DELIVERY_ONLY`.

- [ ] **Step 2: Run to verify section 2 fails** — `python -m tests.test_delivery_apps`; expected `FAIL  2.1`.

- [ ] **Step 3: Implement in `open_ticket()`** — read `delivery_app = (data.get('delivery_app') or 'RAPPI').strip().upper()` only for `DELIVERY`; validate against `('RAPPI','UBER_EATS')` before the cash-session check; pass to `Ticket(...)`. Leave the `RAPPI_ID_REQUIRED` error code as is (mobile reads it); change only its `message` to `'El número de orden es requerido'`.

- [ ] **Step 4: Implement in `close_ticket()`** — parse `app_total_cents = _money(data.get('app_total_cents'), 'app_total_cents')` inside the existing `try` block; right after the payment-type checks, reject when present and `payment_type != 'EXTERNAL'`, and when present and `<= 0`; set `ticket.app_total_cents = app_total_cents` next to `ticket.payment_type = payment_type` only when it was sent.

- [ ] **Step 5: Implement in edit-payment** — add `'app_total_cents'` to `_EDITABLE_PAYMENT_FIELDS`; in the loop, for that field: ticket must be `DELIVERY` else 422 `APP_TOTAL_DELIVERY_ONLY`; value must be `None`, or pass `_money(value, 'app_total_cents')` and be `> 0`, else 422 `INVALID_AMOUNT`.

- [ ] **Step 6: Run the tests** — `python -m tests.test_delivery_apps && python -m tests.test_close_required_total && python -m tests.test_comps_staff`; expected all PASS.

- [ ] **Step 7: Stage** — `git add backend/app/api/tickets.py backend/tests/test_delivery_apps.py`

---

### Task 3: Per-app numbers in `GET /analytics/cash-flow`

**Files:**
- Modify: `backend/app/api/analytics.py` — `cash_flow()` (~line 546)
- Test: `backend/tests/test_delivery_apps.py` (section 3)

**Interfaces:**
- Consumes: Task 1 columns; tickets closed in Task 2's flow.
- Produces: `cash_flow()` JSON gains
  ```
  'por_app': [{'app': 'RAPPI'|'UBER_EATS', 'pedidos': int, 'ventas_menu_cents': int,
               'total_app_cents': int, 'pedidos_con_total': int,
               'diferencia_cents': int, 'pedidos_sin_total': int}]
  ```
  one row per app that has at least one CLOSED `DELIVERY` ticket in the range, ordered `RAPPI`, `UBER_EATS`. `ventas_menu_cents` = sum of `total_cents` of all its closed orders; `total_app_cents` = sum of `app_total_cents` where not null; `diferencia_cents = total_app_cents - (sum of total_cents of the orders that HAVE an app total)` so a missing total never shows as a huge negative; `pedidos_sin_total` = closed orders with `app_total_cents IS NULL`. Range filter on `fecha_mx BETWEEN :f AND :t` from `v_bola8_tickets_cerrados` joined to `tickets` on `ticket_id`, same as the other blocks. `delivery_app IS NULL` on a `DELIVERY` row counts as `RAPPI`.

- [ ] **Step 1: Write the failing test** (section 3; as ADMIN, `GET /api/v1/analytics/cash-flow?from=<today-1>&to=<today+1>`):
  - `3.1` response has `por_app`.
  - `3.2` with the tickets from section 2 plus one CANCELLED Uber Eats order and one still-OPEN Uber Eats order: the `UBER_EATS` row has `pedidos == 1`, `total_app_cents == 15900`, `pedidos_sin_total == 0`; the `RAPPI` row counts the mobile-closed order, `pedidos_sin_total` matches the number of Rappi orders with `app_total_cents` NULL after section 2 (after 2.10 it is 1), and `diferencia_cents` excludes that order's `total_cents`.
  - `3.3` a WAITER/MANAGER token gets the same denial `_guard()` gives today (status code unchanged from other cash-flow calls).

- [ ] **Step 2: Run to verify it fails** — expected `FAIL  3.1`.

- [ ] **Step 3: Implement** — one grouped SQL query in `cash_flow()` (`COALESCE(t.delivery_app,'RAPPI')`, `COUNT(*) FILTER (WHERE ...)`, `SUM(...) FILTER (...)`), `WHERE v.ticket_type = 'DELIVERY' AND v.status = 'CLOSED'`; add `'por_app'` to the returned dict. Note: `v_bola8_tickets_cerrados` is defined in the baseline; check it keeps CLOSED tickets only or filter `status` explicitly.

- [ ] **Step 4: Run** — `python -m tests.test_delivery_apps`; expected all PASS. Then the full suite: `DATABASE_URL=.../billar_scratch_<new> scripts/ci/run_backend_tests.sh` → `All backend CI tests passed.`

- [ ] **Step 5: Stage** — `git add backend/app/api/analytics.py backend/tests/test_delivery_apps.py`

---

### Task 4: Web screens

**Files:**
- Modify: `frontend/src/pages/FloorMapPage.tsx` — buttons (~line 325–347), active-orders lane (~line 350–390), Rappi modal (~line 649–690), `handleOpenRappi` (~line 205)
- Modify: `frontend/src/pages/TicketPage.tsx` — header badge (~line 614), `handleCloseDelivery` (~line 406), close button (~line 1031), closed summary (~line 1076)
- Modify: `frontend/src/components/EditPaymentModal.tsx` — app total field for `DELIVERY` tickets
- Modify: `frontend/src/pages/manager/AnalyticsPage.tsx` — `Caja` (~line 834): "Ventas por app" table
- Modify: `frontend/src/i18n/es.ts`, `frontend/src/i18n/en.ts` — new `delivery` section

**Interfaces:**
- Consumes: Task 2 HTTP fields (`delivery_app`, `app_total_cents`), Task 3 `por_app`.
- Produces: i18n keys under `delivery.*` (es / en):
  - `appName.RAPPI` "Rappi" / "Rappi"; `appName.UBER_EATS` "Uber Eats" / "Uber Eats"
  - `newOrder` "Orden {{app}}" / "{{app}} order"
  - `orderNumber` "Número de orden {{app}}" / "{{app}} order number"
  - `orderNumberRequired` "El número de orden es requerido" / "The order number is required"
  - `closePaid` "Cerrar {{app}} (ya pagado)" / "Close {{app}} (already paid)"
  - `appTotal` "Total del ticket de la app" / "Total on the app's ticket"
  - `appTotalHelp` "Escribe el total que aparece en el ticket de {{app}}." / "Type the total shown on the {{app}} ticket."
  - `appTotalRequired` "Escribe el total de la app para cerrar." / "Enter the app total to close."
  - `appTotalCheck` "El total de la app ({{app_total}}) es muy distinto al de la cuenta ({{menu_total}}). ¿Es correcto?" / "The app total ({{app_total}}) is very different from the bill ({{menu_total}}). Is it correct?"
  - `paidExternal` "{{app}} (externo)" / "{{app}} (external)"
  - `noAppTotal` "Sin total de la app" / "No app total"
  - `byApp` "Ventas por app" / "Sales by app"; columns `orders` "Pedidos"/"Orders", `menuSales` "Ventas a precio de menú"/"Sales at menu prices", `appSales` "Total de la app"/"App total", `difference` "Diferencia"/"Difference", `missing` "Sin total"/"Missing total"

- [ ] **Step 1: Floor map** — keep one modal, parameterised by `app` state (`'RAPPI' | 'UBER_EATS'`); add the "🛵 Orden Uber Eats" button right after "Orden Rappi" (Rappi keeps `bg-orange-*`; Uber Eats uses `bg-emerald-700 hover:bg-emerald-600`; no logos); POST sends `delivery_app`. Lane cards show `t('delivery.appName.' + (t.delivery_app || 'RAPPI'))` in upper case with the matching colour. Note: the lane's `.map(t => ...)` shadows `t` from `useTranslation` — rename the loop variable.

- [ ] **Step 2: Ticket page** — header badge and close-button text use the app name; `handleCloseDelivery` opens a small dialog (reuse the page's existing modal styling) with `PesoInput` for the app total, the help line, and the menu total for reference; "Cerrar" is disabled until the value is > 0; if `app_total < total_cents` or `app_total > 2 * total_cents`, show `appTotalCheck` with a confirm step before sending; POST body adds `app_total_cents`. Remove the old `confirm('¿Cerrar orden Rappi…')`. Closed summary: `paidExternal` with the app name, plus the app total (or `noAppTotal`).

- [ ] **Step 3: Edit payment modal** — for `ticket.ticket_type === 'DELIVERY'` show a `PesoInput` "Total del ticket de la app" prefilled from `ticket.app_total_cents`; send `app_total_cents` only when changed (empty → `null`). Do not offer CASH/CARD changes on a delivery order beyond what the modal already does today.

- [ ] **Step 4: Analytics → Caja** — under the payment-mix chart, a "Ventas por app" table from `d.por_app` (hide the table when the array is empty); `formatMXN` for money; the "Sin total" column highlighted amber when > 0.

- [ ] **Step 5: Build** — `cd frontend && npm ci && npm run build`; expected: build succeeds with no TypeScript errors.

- [ ] **Step 6: Check on the local stack** — rebuild `backend`/`frontend` (`docker compose build backend frontend && docker compose up -d backend frontend`), apply migration 059 on the local DB after a `pg_dump -Fc` backup, then in the browser: open an Uber Eats order, add an item, close it with an app total; close a Rappi order and confirm it cannot close without the total; edit the total with PIN; see both rows in Analytics → Caja. Report what was seen.

- [ ] **Step 7: Stage** — `git add frontend/src/pages/FloorMapPage.tsx frontend/src/pages/TicketPage.tsx frontend/src/components/EditPaymentModal.tsx frontend/src/pages/manager/AnalyticsPage.tsx frontend/src/i18n/es.ts frontend/src/i18n/en.ts`

---

### Task 5: Hand-off notes

**Files:**
- Create: `docs/DEPLOY-DELIVERY-APPS.md` (short: what changes for staff, migration 059 runs by itself through the nightly updater after CJ promotes, how to check: `SELECT delivery_app, count(*) FROM tickets WHERE ticket_type='DELIVERY' GROUP BY 1` shows only `RAPPI` right after the update; what Girish's mobile app would need, copied from the spec).

- [ ] **Step 1: Write the note** and stage it: `git add docs/DEPLOY-DELIVERY-APPS.md docs/superpowers/specs/2026-11-28-delivery-apps-design.md docs/superpowers/plans/2026-11-28-delivery-apps.md`
- [ ] **Step 2: Draft the PR description** in the report (not opened): summary, the high-risk call-out (migration 059; ticket close and edit-payment), test evidence, the mobile gap.
