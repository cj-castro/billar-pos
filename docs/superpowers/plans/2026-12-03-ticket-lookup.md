# Ticket Lookup by Receipt Code Implementation Plan (Part A)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A manager types the 6-character code printed on a receipt (e.g. `3FA9C2`), finds the ticket, and fixes its payment when the rules allow; payment edits of tickets whose money belongs to a closed register become owner-only.

**Architecture:** A small service (`ticket_lookup_svc`) owns the receipt code, the "current session" rule and the edit permission. `edit_payment`, `GET /tickets/<id>` and a new `GET /tickets/lookup` use it. The Caja page gets a search box; the ticket page and Caja lists show the code and gate "Editar Pago" on `can_edit_payment`.

**Tech Stack:** Flask + SQLAlchemy + PostgreSQL (backend), React + TypeScript + TanStack Query (frontend). Plain-script tests (`python -m tests.<name>`, PASS/FAIL, non-zero exit on failure).

**Spec:** `docs/superpowers/specs/2026-12-03-ticket-lookup-cash-in-receipt-preview-design.md`, Part A.

## Global Constraints

- Work on a new branch `feat/ticket-lookup` in a worktree off `main` (`ab81882b` or newer). Never touch `mobile/`. Do not commit `.claude/`, `deploy/`, `diagrams/`, `scripts/CLAUDE.md`, `scripts/restoredb.md`, `scripts/settings.json`, `telegram-bot.zip`.
- CJ commits, pushes, opens and merges PRs only on his word. Stage the work; do not commit or push unless he says so.
- Receipt code = last 6 characters of the ticket UUID, uppercase. Input normalization: strip `#` and spaces, uppercase; valid only as exactly 6 characters of `0-9A-F`.
- "In the current session" = a cash session is OPEN and `ticket.opened_at >= session.opened_at` (the `_build_summary` rule, `backend/app/api/cash_session.py:554`).
- `can_edit_payment` = ticket is `CLOSED` and (JWT role is `ADMIN`, or JWT role is `MANAGER` and the ticket is in the current session). WAITER and any other role: false. Decided by the JWT role, never by whose PIN was typed.
- 403 body: `{'error': 'OWNER_ONLY_CLOSED_SESSION', 'message': 'Este ticket es de una caja ya cerrada. Solo el dueño puede editar su pago.'}`.
- Lookup: `GET /api/v1/tickets/lookup?code=...`, MANAGER or ADMIN, `@limiter.limit("30 per minute")`, newest first by `opened_at`, at most 20 rows; 422 `{'error': 'INVALID_CODE', 'message': 'El código son 6 letras o números del recibo, ej. 3FA9C2.'}`.
- UI text in both `frontend/src/i18n/es.ts` and `en.ts`. Spanish is primary.
- High-risk area (payments): the PR description must say so. Do not weaken an existing test; `test_delivery_apps` edit-payment checks (run as ADMIN) must pass unchanged.

## Review Focus

1. A manager types the OWNER's PIN on an old-session ticket: must still get 403 (Task 1 test 1.6).
2. An overnight ticket (opened before the register closed, closed after the new one opened): owner-only, although the Tickets tab lists it (Task 1 test 1.7).
3. No session is open at all (between a close and the next opening): a manager can edit nothing, the owner can (Task 1 test 1.9).
4. Two tickets share the same last 6 characters: both are returned, newest first (Task 2 test 2.6).
5. A code typed as `#3fa9c2 ` (hash, lowercase, trailing space) finds the ticket (Task 2 test 2.2).

---

### Task 1: Edit-payment rule, receipt code and permission flag

**Files:**
- Create: `backend/app/services/ticket_lookup_svc.py`
- Modify: `backend/app/api/tickets.py` (`get_ticket` ~line 304, `edit_payment` ~line 1479)
- Modify: `backend/app/api/cash_session.py` (`_ticket_summary` ~line 539: add `'code'`)
- Create: `backend/tests/test_ticket_lookup.py`
- Modify: `backend/tests/ci_suite.txt` (append `test_ticket_lookup`)

**Interfaces:**
- Produces (in `ticket_lookup_svc`):
  - `receipt_code(ticket_id: str) -> str` (last 6 chars, uppercase)
  - `normalize_code(raw: str | None) -> str | None` (None when invalid)
  - `current_session() -> CashSession | None` (newest OPEN session)
  - `in_current_session(ticket: Ticket, session: CashSession | None = <looked up>) -> bool`
  - `can_edit_payment(ticket: Ticket, role: str | None, session=<looked up>) -> bool`
  - `find_by_code(code: str, limit: int = 20) -> list[Ticket]` (used in Task 2)
- `GET /tickets/<id>` response gains `code: str` and `can_edit_payment: bool`.
- `/cash/current/tickets` rows gain `code: str` (kept in blind mode; it is not money).

- [ ] **Step 1: Write the failing test file `backend/tests/test_ticket_lookup.py`**

Copy the scratch-DB guard, `check()` and `scalar()` from `backend/tests/test_delivery_apps.py`. Fixture (self-made; a fresh CI database has no bar data): one ADMIN (existing), one new MANAGER with PIN `5731`, the ADMIN's PIN set to `8462`, JWT headers `HA` (ADMIN) and `HM` (MANAGER) via `create_access_token(identity=..., additional_claims={'role': ...})`. Ensure one OPEN cash session exists (insert one if none, as `test_delivery_apps` does) and read its `opened_at` as `S`. Insert CLOSED tickets by SQL with `payment_type='CASH'`, `total_cents=10000`:
- `cur`: opened_at = `S + 1 minute`, closed_at = `S + 2 minutes`
- `old`: opened_at = `S - 2 days`, closed_at = `S - 2 days + 1 hour`
- `night`: opened_at = `S - 10 minutes`, closed_at = `S + 5 minutes`

Call `limiter.reset()` (from `app.extensions`) before each edit-payment call. Section 1 checks:

```python
# 1.1  GET /tickets/<cur> as manager: code == cur[-6:].upper(), can_edit_payment True
# 1.2  GET /tickets/<old> as manager: can_edit_payment False; as admin: True
# 1.3  GET /tickets/<cur> as a WAITER token: can_edit_payment False
# 1.4  manager edit-payment on cur (pin 5731, reason 'pago equivocado', payment_type 'CARD') -> 200, payment_type CARD
# 1.5  manager edit-payment on old (pin 5731) -> 403 OWNER_ONLY_CLOSED_SESSION, payment_type still CASH,
#      and no TICKET_EDIT_PAYMENT_BAD_PIN or TICKET_EDIT_PAYMENT audit row for old
# 1.6  manager edit-payment on old with the ADMIN's PIN 8462 -> 403 OWNER_ONLY_CLOSED_SESSION
# 1.7  manager edit-payment on night -> 403 OWNER_ONLY_CLOSED_SESSION
# 1.8  admin edit-payment on old (pin 8462) -> 200, payment_type CARD, one TICKET_EDIT_PAYMENT audit row
# 1.9  with the OPEN session set to CLOSED (UPDATE in a try/finally that restores it):
#      manager on cur -> 403 OWNER_ONLY_CLOSED_SESSION; admin on cur -> 200
# 1.10 /cash/current/tickets as manager: the row for cur has code == cur[-6:].upper()
```

End with `print(f"\n{passed} passed, {failed} failed")` and `sys.exit(1 if failed else 0)`. Clean up the inserted tickets and the manager in a final `try/finally` (delete audit rows for them first).

- [ ] **Step 2: Run it and watch it fail**

Run (scratch DB built by `scripts/ci/run_backend_tests.sh`, or the `docker run` line in the test's docstring with an image built from this branch):
`cd backend && python -m tests.test_ticket_lookup`
Expected: FAIL on 1.1 (`code` missing), 1.5–1.7 (200 instead of 403), 1.10.

- [ ] **Step 3: Implement `ticket_lookup_svc` and wire it in**

- `current_session()`: `CashSession.query.filter_by(status='OPEN').order_by(CashSession.opened_at.desc()).first()`.
- `find_by_code`: `Ticket.query.filter(func.upper(func.right(Ticket.id, 6)) == code).order_by(Ticket.opened_at.desc()).limit(limit).all()`.
- `get_ticket`: add `d['code']` and `d['can_edit_payment']` using `get_jwt().get('role')`.
- `edit_payment` new order: role check (unchanged) → reason → `Ticket.query.get_or_404` (no lock) → if not `can_edit_payment(ticket, claims.get('role'))` and status is `CLOSED`: return the 403 body above → PIN check (unchanged) → `with_for_update()` reload → status check (unchanged) → rest unchanged. Keep the `TICKET_NOT_CLOSED` 409 for non-closed tickets (check status before the permission check so an OPEN ticket still gets 409).
- `_ticket_summary`: add `'code': receipt_code(t.id)`.

- [ ] **Step 4: Run it and watch it pass**

Run: `cd backend && python -m tests.test_ticket_lookup`
Expected: all Section 1 checks PASS, exit 0. Also run `python -m tests.test_delivery_apps`: all PASS (unchanged).

- [ ] **Step 5: Stage**

`git add backend/app/services/ticket_lookup_svc.py backend/app/api/tickets.py backend/app/api/cash_session.py backend/tests/test_ticket_lookup.py backend/tests/ci_suite.txt`

---

### Task 2: `GET /api/v1/tickets/lookup`

**Files:**
- Modify: `backend/app/api/tickets.py` (new route next to `get_ticket`; Flask matches the static `/lookup` before `/<ticket_id>`)
- Modify: `backend/tests/test_ticket_lookup.py` (Section 2)

**Interfaces:**
- Consumes: `normalize_code`, `find_by_code`, `receipt_code`, `in_current_session`, `can_edit_payment`, `current_session` from Task 1.
- Produces: `GET /api/v1/tickets/lookup?code=` → `200 [{id, code, status, resource_code, customer_name, opened_at, closed_at, total_cents, payment_type, payment_type_2, tip_cents, edited_after_close, in_current_session, can_edit_payment}]` (ISO strings for dates, as `to_dict` does).

- [ ] **Step 1: Add Section 2 to the test (failing)**

```python
# 2.1  manager GET /tickets/lookup?code=<cur code> -> 200, one row, id == cur, can_edit_payment True,
#      in_current_session True, payment_type and total_cents present
# 2.2  code given as '#' + code.lower() + ' ' -> same single row
# 2.3  code 'ABC12' (5), 'ABC1234' (7), 'ABCDEG' (G) -> 422 INVALID_CODE each
# 2.4  WAITER token -> 403
# 2.5  lookup old as manager -> can_edit_payment False, in_current_session False; as admin -> True
# 2.6  insert a second ticket whose id ends with the same 6 chars as cur (build the uuid by
#      replacing its last 6 chars) with a newer opened_at -> both returned, newer first
# 2.7  an unknown valid code -> 200 []
```

- [ ] **Step 2: Run it and watch it fail**

Run: `cd backend && python -m tests.test_ticket_lookup`
Expected: Section 2 FAIL (404 or 405 on `/tickets/lookup`).

- [ ] **Step 3: Implement the route `ticket_lookup()`**

`@jwt_required()`, `@limiter.limit("30 per minute")`; role must be MANAGER or ADMIN (403 `FORBIDDEN` otherwise); 422 body from Global Constraints when `normalize_code` returns None. Look the current session up once and pass it to `in_current_session` / `can_edit_payment` for every row.

- [ ] **Step 4: Run it and watch it pass**

Run: `cd backend && python -m tests.test_ticket_lookup`
Expected: every check PASS, exit 0.

- [ ] **Step 5: Stage**

`git add backend/app/api/tickets.py backend/tests/test_ticket_lookup.py`

---

### Task 3: Frontend: search box, code on screen, gated "Editar Pago"

**Files:**
- Create: `frontend/src/components/TicketLookup.tsx`
- Modify: `frontend/src/pages/manager/CashSessionPage.tsx`: render `<TicketLookup />` right below the open/closed status header (~line 506), OUTSIDE the `{status?.open && s && (...)}` tabs block (~line 550), so it works when the register is closed too; in the Tickets tab list (~line 942) show `#{t.code}` in each row
- Modify: `frontend/src/pages/TicketPage.tsx` (~line 1153: button only when `isManager && ticket.can_edit_payment`; show `#{ticket.code}` next to the closed-ticket title)
- Modify: `frontend/src/i18n/es.ts`, `frontend/src/i18n/en.ts` (new `ticketLookup` block)

**Interfaces:**
- Consumes: `GET /tickets/lookup` (Task 2), `code` and `can_edit_payment` on `GET /tickets/<id>` and `code` on `/cash/current/tickets` rows (Task 1). `EditPaymentModal` props `{ticket, onClose, onSaved}` (existing).
- Produces: `export default function TicketLookup(): JSX.Element`.

- [ ] **Step 1: Add the strings (both files)**

`ticketLookup` keys, Spanish: `title: 'Buscar ticket por código del recibo'`, `placeholder: 'ej. 3FA9C2'`, `search: 'Buscar'`, `invalid: 'El código son 6 letras o números del recibo, ej. 3FA9C2.'`, `none: 'No hay ningún ticket con ese código.'`, `open: 'Abrir'`, `editPayment: '✏️ Editar Pago'`, `ownerOnly: 'Caja ya cerrada: solo el dueño puede editar el pago.'`, `edited: '✏️ editado'`. English equivalents in `en.ts`.

- [ ] **Step 2: Build `TicketLookup`**

Text input + button; on submit, `client.get('/tickets/lookup', {params: {code}})`. Validate client-side with the same rule (show `invalid`). Each result row: `#code`, status, table (`resource_code`), customer, closed time, total, payment type, `edited` badge; buttons: `open` (navigate to `/ticket/:id`), `editPayment` only when `can_edit_payment` (opens `EditPaymentModal`; on save, re-run the search and invalidate `['cash-tickets']`, the Caja list's query key); otherwise, for closed tickets, the `ownerOnly` line. Tailwind classes in the existing slate/sky style of `CashSessionPage`.

- [ ] **Step 3: Gate the ticket page button and show the codes**

`TicketPage`: `{isManager && ticket.can_edit_payment && (...)}`; `#${ticket.code}` shown in the closed view. `CashSessionPage` list rows: `#{t.code}` next to the customer name.

- [ ] **Step 4: Build**

Run: `cd frontend && npm ci && npm run build`
Expected: build succeeds with no TypeScript errors.

- [ ] **Step 5: Check by hand on a local stack**

As a manager: search a current-session code → "Editar Pago" opens and saves; search an old code → `ownerOnly` line, no button; open the old ticket → no "Editar Pago". As the owner: both editable. Close the register and search again as the owner: the search box is still there and the edit works. Note in the PR that this was checked by hand (no frontend test runner).

- [ ] **Step 6: Stage**

`git add frontend/src/components/TicketLookup.tsx frontend/src/pages/manager/CashSessionPage.tsx frontend/src/pages/TicketPage.tsx frontend/src/i18n/es.ts frontend/src/i18n/en.ts`

---

### Task 4: Full checks and PR text

**Files:** none new.

- [ ] **Step 1: Full backend suite on an empty scratch database**

Run: `DATABASE_URL=postgresql://.../billar_scratch_<x> scripts/ci/run_backend_tests.sh`
Expected: `All backend CI tests passed.`

- [ ] **Step 2: Frontend build**

Run: `cd frontend && npm run build`
Expected: success.

- [ ] **Step 3: Draft the PR description (do not open the PR)**

Title: "Find a ticket by its receipt code; old payments are owner-only". Must state: high-risk area (payments, `edit_payment`); the new 403 for managers on tickets outside the open register; overnight tickets are owner-only; for Girish: managers editing old tickets from the app now get 403 `OWNER_ONLY_CLOSED_SESSION`, and `GET /tickets/<id>` gains `code` and `can_edit_payment`; frontend checked by build and by hand.
