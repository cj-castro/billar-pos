# Cash Put Into the Drawer ("Entrada de efectivo") Implementation Plan (Part B)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A manager (with a manager PIN) or the owner records cash put into the open drawer (refilling the fund or covering tips), and it counts in the expected cash, so it no longer shows up as an unexplained difference.

**Architecture:** A new `cash_entries` table (model + migration 061) holds each entry on its cash session. Three endpoints under `/api/v1/cash` add, list and (owner only) delete entries. `_build_summary` adds the entries to the expected cash, so the close, the history and the phone all get it. The Caja page gets a form next to Gastos and a summary line; the daily email shows a line when there are entries.

**Tech Stack:** Flask + SQLAlchemy + PostgreSQL (SQL migrations), React + TypeScript + TanStack Query. Plain-script tests (`python -m tests.<name>`).

**Spec:** `docs/superpowers/specs/2026-12-03-ticket-lookup-cash-in-receipt-preview-design.md`, Part B (and "Calls made after the builder check" items 3 and 6).

## Global Constraints

- New branch `feat/cash-entries` in a worktree off `origin/main` (Parts A and C are separate unmerged branches; do not base on them). Never touch `mobile/`. Stage only; CJ commits.
- Money is integer cents. High-risk area (cash sessions, migration, model): the PR says so.
- Table `cash_entries`: `id` String(36) uuid PK, `session_id` FK `cash_sessions.id` NOT NULL, `amount_cents` Integer NOT NULL, `source` String(10) NOT NULL, `note` Text NOT NULL, `created_by` FK `users.id` NOT NULL, `authorized_by` FK `users.id` NOT NULL, `created_at` timestamptz NOT NULL default now. Named constraints, identical in the model (`__table_args__`) and the SQL: `ck_cash_entries_amount_positive` (`amount_cents > 0`), `ck_cash_entries_source` (`source IN ('SAFE','OWNER','OTHER')`), `ck_cash_entries_note_not_blank` (`length(btrim(note)) > 0`); index `ix_cash_entries_session_id`.
- `init-db` runs `db.create_all()` before migrations (`backend/app/__init__.py:167`), so the model creates the table first on a fresh database; `061_cash_entries.sql` must succeed when the table already exists, and when it does not.
- `POST /api/v1/cash/current/entries`, MANAGER or ADMIN, body `{amount_cents, source, note, pin}`:
  - `amount_cents` a real int (not bool, float or string), 1 to 100000000, else 422 `{'error': 'VALIDATION', 'field': 'amount_cents', 'message': 'El monto debe ser mayor que $0.'}`
  - `source` in `SAFE`/`OWNER`/`OTHER`, else 422 `{'error': 'VALIDATION', 'field': 'source', 'message': 'Origen inválido.'}`
  - `note` stripped, 1 to 500 chars, else 422 `{'error': 'VALIDATION', 'field': 'note', 'message': 'Escribe una nota: de dónde viene el efectivo.'}`
  - no OPEN session: 404 `{'error': 'NO_OPEN_SESSION'}`
  - PIN via `verify_manager_pin` (`backend/app/api/auth.py:86`); wrong: 401 `{'error': 'INVALID_PIN', 'message': 'PIN incorrecto'}` and audit `CASH_ENTRY_BAD_PIN`
  - success: 201 with the entry; `authorized_by` = the PIN's user; audit `CASH_ENTRY_ADDED` with the entry as `after`
- `GET /api/v1/cash/current/entries`: MANAGER or ADMIN, newest first.
- `DELETE /api/v1/cash/entries/<id>`: ADMIN only (open or closed session), audit `CASH_ENTRY_DELETED` with the entry as `before`; 404 when unknown.
- Expected cash = opening fund + cash sales + cash tips − cash expenses − tips paid + cash entries. Summary gains `cash_in_cents` and `cash_entries` (list). They are not removed in blind mode.
- UI text in `es.ts` and `en.ts`; Spanish primary.

## Review Focus

1. A manager adds an entry during a blind count: the summary they get shows the entry but still no expected cash or difference (Task 2 test 2.4).
2. An entry is added, then the register closes: the closed session's summary and over/short include it (Task 2 test 2.3).
3. The owner deletes an entry from an already closed night: that night's expected cash drops and the deletion is audited (Task 2 test 2.5).
4. A waiter's PIN, or an inactive manager's PIN, is typed: 401, no entry (Task 1 test 1.7).
5. `amount_cents` sent as `"500"`, `5.5` or `true`: 422 (Task 1 test 1.4).

---

### Task 1: Model, migration 061 and the three endpoints

**Files:**
- Modify: `backend/app/models/cash_session.py` (class `CashEntry` next to `Expense`, with `to_dict()`; on `CashSession` add `entries = db.relationship('CashEntry', backref='session', lazy='dynamic', cascade='all,delete-orphan')`)
- Create: `backend/migrations/sql/061_cash_entries.sql` (copy the shape of `060_loyalty.sql`: header comment, `BEGIN;`, guard `IF NOT _applied('060')`, `CREATE TABLE IF NOT EXISTS`, named constraints added only when missing (DO block on `pg_constraint`), `CREATE INDEX IF NOT EXISTS`, `schema_migrations` row `('061', 'cash_entries', ...)`, `COMMIT;`)
- Modify: `backend/migrations/sql/manifest.txt` (append `061_cash_entries`)
- Modify: `backend/app/api/cash_session.py` (three routes after the expenses routes, ~line 750; validation in a small helper in `backend/app/services/cash_entry_svc.py` if it keeps the route short)
- Create: `backend/tests/test_cash_entries.py` (Section 1); Modify: `backend/tests/ci_suite.txt` (append `test_cash_entries`)

**Interfaces:**
- Produces: `CashEntry` model (`to_dict()` keys: `id, session_id, amount_cents, source, note, created_by, authorized_by, created_at`); `CashSession.entries`; the three routes with the bodies in Global Constraints.

- [ ] **Step 1: Write Section 1 of `backend/tests/test_cash_entries.py` (failing)**

Scratch-DB guard, `check()`, `scalar()` and the raw-connection `run_migration()` from `backend/tests/test_delivery_apps.py`. Self-made fixture: a MANAGER with PIN `5731`, the ADMIN's PIN set to `8462`, a WAITER with PIN `2468`, an inactive MANAGER with PIN `9753`; tokens `HA`, `HM`, `HW`; use the newest OPEN session or insert one.

```python
# 1.1  table cash_entries exists with the three named constraints and the index (pg_constraint / pg_indexes)
# 1.2  running 061 again raises nothing; schema_migrations has exactly one '061' row
# 1.3  manager POST {amount_cents: 50000, source: 'SAFE', note: '  Reponer fondo ', pin: '5731'} -> 201,
#      note stored 'Reponer fondo', authorized_by == manager id, one CASH_ENTRY_ADDED audit row
# 1.4  amount_cents 0, -1, 100000001, '500', 5.5, True -> 422 field amount_cents (each)
# 1.5  source 'BANK' -> 422 field source; note '   ' and 501 chars -> 422 field note
# 1.6  pin '0000' -> 401 INVALID_PIN, no entry, one CASH_ENTRY_BAD_PIN audit row
# 1.7  waiter's PIN '2468' and inactive manager's PIN '9753' -> 401 each
# 1.8  waiter token POST and GET -> 403
# 1.9  GET as manager -> newest first, contains 1.3's entry
# 1.10 manager DELETE -> 403; admin DELETE -> 200, row gone, CASH_ENTRY_DELETED audit with before == the entry; again -> 404
# 1.11 with every OPEN session set CLOSED (restore all in finally): POST -> 404 NO_OPEN_SESSION
```

Clean up everything inserted in a final `finally` (entries, audit rows, users, any inserted session).

- [ ] **Step 2: Run, see it fail** — `<runner> test_cash_entries`: FAIL (table missing / 404 routes).
- [ ] **Step 3: Implement** model, migration, manifest line, routes.
- [ ] **Step 4: Run, see it pass**; then `<runner> test_cash_entries --fresh` (fresh DB: model creates the table, then 061 runs) also passes.
- [ ] **Step 5: Stage** the files above.

---

### Task 2: Expected cash, summaries and the daily email

**Files:**
- Modify: `backend/app/api/cash_session.py` (`_build_summary` ~line 554-695: `cash_in = sum(e.amount_cents for e in session.entries)`; add to `expected_cash`; return `cash_in_cents` and `cash_entries`)
- Modify: `backend/app/services/email_report_svc.py` (`_summary` ~line 56: `out['cash_in_cents']` = SUM of `cash_entries.amount_cents` with `created_at >= f AND created_at < t`; `_build_html`: one row "Entradas de efectivo" with `_pesos(...)` in the summary section only when > 0)
- Modify: `backend/tests/test_cash_entries.py` (Section 2)

**Interfaces:** consumes `CashSession.entries` (Task 1). Produces summary keys `cash_in_cents: int`, `cash_entries: list[dict]` (CashEntry.to_dict()).

- [ ] **Step 1: Section 2 (failing)**

```python
# 2.1  GET /cash/current/summary as admin: expected_cash_cents rises by exactly the entry amounts
#      (compare before/after adding 30000), cash_in_cents == sum of entries, cash_entries lists them
# 2.2  an entry with no other change keeps every other summary key unchanged
# 2.3  close the session with the legacy body {closing_cash_counted_cents: expected} as admin
#      -> GET /cash/<id>/summary: cash_over_short_cents == 0 and cash_in_cents included
#      (open a fresh session first so the test owns it; restore whatever OPEN session existed)
# 2.4  manager GET /cash/current/summary while the session is OPEN: has cash_in_cents and cash_entries,
#      has NO expected_cash_cents and NO cash_over_short_cents
# 2.5  admin DELETE the entry of the session closed in 2.3 -> that summary's expected_cash_cents drops by its amount
# 2.6  email: email_report_svc._summary(f, t) for a window containing an entry -> cash_in_cents == amount;
#      _build_html(...) contains 'Entradas de efectivo' and the amount; with cash_in_cents 0 it does not
```

- [ ] **Step 2: Run, see it fail** · **Step 3: Implement** · **Step 4: Run, see it pass** (`<runner> test_cash_entries`, then `<runner> test_delivery_apps --fresh` stays green)
- [ ] **Step 5: Stage**.

---

### Task 3: Frontend: the form, the list, the summary line

**Files:**
- Modify: `frontend/src/pages/manager/CashSessionPage.tsx`
  - Gastos tab (`activeTab === 'expenses'`, ~line 994): a second card "Entrada de efectivo": amount in pesos (sent as integer cents), source select (Caja fuerte / Dueño / Otro → `SAFE`/`OWNER`/`OTHER`), note; the button opens `ManagerPinDialog` and posts with the PIN from its `onConfirm(managerId, managerName, pin)` third argument. Below it, the session's entries (newest first; amount, source, note, time with `formatLocal`); a delete button only for the owner (`isAdmin`) with a confirm.
  - Summary card (~line 658, next to "📥/📤 Gastos en efectivo"): "📥 Entradas de efectivo +$X" when `s.cash_in_cents > 0`.
  - History detail (~line 1249, next to "- Gastos Efectivo"): "+ Entradas de efectivo" when `viewingSummary.cash_in_cents > 0`, and the entry list.
  - After add/delete, invalidate the same queries an expense add invalidates, plus `['cash-entries']`.
- Modify: `frontend/src/i18n/es.ts`, `en.ts`: block `cash.entries` — Spanish: `title: 'Entrada de efectivo'`, `help: 'Efectivo que entra a la caja: reponer el fondo o cubrir propinas. Al abrir: primero cuenta y abre la caja, luego mete el efectivo y regístralo aquí.'`, `amount: 'Monto ($)'`, `source: 'De dónde viene'`, `sourceSafe: 'Caja fuerte'`, `sourceOwner: 'Dueño'`, `sourceOther: 'Otro'`, `note: 'Nota'`, `notePlaceholder: 'ej. Reponer fondo'`, `add: 'Registrar entrada (PIN)'`, `added: 'Entrada registrada'`, `list: 'Entradas de esta caja'`, `none: 'No hay entradas.'`, `delete: 'Borrar'`, `deleteConfirm: '¿Borrar esta entrada? Cambia el efectivo esperado.'`, `summaryLine: 'Entradas de efectivo'`; and change `cash.count.tipsNotCovered` to `'No alcanza para pagar todas las propinas: faltan {{missing}}. Si el dueño pone efectivo, regístralo en "Entrada de efectivo" y vuelve a contar.'` English equivalents.

**Interfaces:** consumes Task 1's endpoints and Task 2's summary keys.

- [ ] **Step 1: Strings** · **Step 2: form, list, delete** · **Step 3: summary and history lines**
- [ ] **Step 4: Build** `cd frontend && npm ci && npm run build` — succeeds, no TypeScript errors.
- [ ] **Step 5: Stage**. (Hand check by CJ in Task 4.)

---

### Task 4: Full checks, hand check, PR text

- [ ] Full backend suite on a fresh empty scratch DB: `All backend CI tests passed.`
- [ ] Frontend build passes.
- [ ] Throwaway copy from the branch for CJ: open the register, add an entry as manager with PIN, see it in Gastos and the summary; close; owner sees it in the history and can delete it.
- [ ] PR description (not opened): high-risk (cash sessions, migration 061, model); expected-cash formula change; for Girish: the phone's close gets expected cash from the backend, so entries count automatically; the app cannot add entries (it would need a form calling `POST /cash/current/entries` with `pin`).
