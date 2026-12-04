# Pending Tips ("Propinas pendientes") Implementation Plan (Part D)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When the drawer cannot cover the tips at close, the unpaid part is recorded as tips owed (split floor / bar / kitchen), the close shows no false surplus, the next close pays the pending tips first, and the owner can pay them down from outside the drawer.

**Architecture:** A ledger table `tip_debt_moves` holds every change of the debt (owed at a close, paid at a close, paid by the owner), per area; the balance is its sum. Four nullable columns on `cash_sessions` record what each close owed and paid. `tip_debt_svc` owns the arithmetic. The close sends the tips it actually paid; the backend validates it and records the moves. Expected cash subtracts the tips PAID (closed sessions) and the tips DUE including pending (open session), everywhere expected cash is computed (`_build_summary` and the analytics view).

**Tech Stack:** Flask + SQLAlchemy + PostgreSQL (SQL migrations, SQL analytics view), React + TypeScript + TanStack Query. Plain-script tests.

**Spec:** `docs/superpowers/specs/2026-12-03-ticket-lookup-cash-in-receipt-preview-design.md`, Part D (and "Calls made after the builder check" items 7-9).

## Global Constraints

- Branch `feat/pending-tips` in a worktree off `origin/main` (`64d16654` or newer, which has Part B). Never touch `mobile/`. Stage only; CJ commits.
- Money is integer cents. High-risk (cash sessions, tips paid at close, migration/model, analytics view, deploy template): the PR says so.
- Migration `062_pending_tips.sql` (guard on 061; model and SQL identical; idempotent; works when `create_all` made things first):
  - `cash_sessions` gains nullable `tips_due_cents`, `tips_paid_cents`, `tips_pending_in_cents`, `tips_pending_after_cents` (all Integer). NULL = closed before this feature, or not closed yet.
  - Table `tip_debt_moves`: `id` uuid PK, `kind` String(20) NOT NULL in (`OWED_AT_CLOSE`, `PAID_AT_CLOSE`, `PAID_BY_OWNER`) (constraint `ck_tip_debt_moves_kind`), `session_id` FK `cash_sessions.id` NULL, `floor_cents`, `bar_cents`, `kitchen_cents` Integer NOT NULL (signed: + owed, − paid), `amount_cents` Integer NOT NULL = their sum (constraint `ck_tip_debt_moves_sum`), `note` Text NULL, `created_by` FK users NOT NULL, `authorized_by` FK users NULL, `created_at` timestamptz NOT NULL default now(); index `ix_tip_debt_moves_session_id`.
- "Smallest coin" = the smallest denomination of the venue currency (`cash_count_svc.denominations(currency)`; MXN: 50 cents).
- Split of an amount by area: `split(amount, pct) -> (floor, bar, kitchen)` with the tip distribution percentages in force at that moment (`TipDistributionConfig` row 1), floor and bar rounded down, kitchen gets the remainder, so the three always add up to the amount.
- Paying order at close: pending first, then that night's tips. Pending paid at close is taken from each area in proportion to that area's pending balance (`split_by_balance(amount, balances)`: proportional, rounded down, remainder to the area with the largest balance; never more than an area's balance).
- Close body (count-by-denomination close only) gains `tips_paid_cents` (int ≥ 0). Backend, with `due = tonight's tips + pending_in`:
  - `tips_paid_cents` not an int, a bool or negative: 422 `{'error': 'VALIDATION', 'field': 'tips_paid_cents', 'message': 'Propinas pagadas inválidas.'}`. More than due (the tips changed while the manager was closing): 422 `{'error': 'TIPS_CHANGED', 'field': 'tips_paid_cents', 'message': 'Las propinas cambiaron. Vuelve a cargar y cierra otra vez.'}`.
  - `unpaid = due − paid`. If `unpaid < smallest coin`: no debt, recorded as fully paid (today's centavos rule).
  - No-change rule: if a bill or coin left in the after-tips `count` is not bigger than `unpaid` (it could pay part of it): 422 `{'error': 'TIPS_UNPAID_WITH_CASH', 'message': 'Quedan propinas sin pagar y en la caja hay billetes o monedas para pagarlas. Paga las propinas con ese efectivo.'}`. When every piece left is bigger than `unpaid` (no change, e.g. tips $150 with two $100 bills), or the drawer is empty, the close goes on.
  - Otherwise `unpaid` becomes debt.
  - Legacy close (no `count`, or the switch off) and the phone's close: all tips count as paid, pending included (pending_after 0), as today.
- Expected cash: closed session with `tips_paid_cents` not NULL subtracts `tips_paid_cents`; otherwise (open session, or old/legacy close) subtracts `tip_payout_cents` = tonight's tips + pending_in (pending_in is 0 for closes before this feature). The analytics view `v_bola8_flujo_caja` must give the same answer (parity test).
- Owner payment: `POST /api/v1/cash/tip-debt/payments` ADMIN only, body `{amount_cents, note, pin}`; amount int 1..current balance, else 422 `{'error': 'VALIDATION', 'field': 'amount_cents', 'message': 'El monto debe ser entre $0.01 y lo pendiente.'}`; note stripped 1..500 chars; PIN via `verify_manager_pin` (401 `INVALID_PIN`, audit `TIP_DEBT_BAD_PIN`); allocated with `split_by_balance`; audit `TIP_DEBT_PAID_BY_OWNER`. `GET /api/v1/cash/tip-debt` MANAGER or ADMIN: `{balance_cents, floor_cents, bar_cents, kitchen_cents, moves: [...] (ADMIN only, newest first, last 50)}`.
- UI text in `es.ts` and `en.ts`; Spanish primary.

## Review Focus

1. Three slow nights in a row, nobody refills: the debt grows each night, the next richer night pays it first, and the balance per area never goes negative (Task 1 test 1.8).
2. A drawer that covers tonight's tips except the centavos: no debt, no refusal (Task 1 test 1.5).
3. The tip percentages change between two closes: the area split of old debt does not change (Task 1 test 1.9).
4. A manager closes with the switch off (legacy) while debt exists: debt cleared as paid, as the spec says; the over/short reflects it (Task 1 test 1.7).
5. Owner pays more than the balance, or on a night with no debt: 422, nothing recorded (Task 2 test 2.3).

---

### Task 1: Ledger, migration 062, the close, expected cash

**Files:**
- Modify: `backend/app/models/cash_session.py` (`TipDebtMove` model; four columns on `CashSession`; same names as the SQL)
- Create: `backend/migrations/sql/062_pending_tips.sql`; Modify: `manifest.txt` (append `062_pending_tips`)
- Create: `backend/app/services/tip_debt_svc.py`: `split(amount: int, pct: tuple[int,int,int]) -> tuple[int,int,int]`; `split_by_balance(amount: int, balances: tuple[int,int,int]) -> tuple[int,int,int]`; `balances() -> tuple[int,int,int]` (sum of moves per area); `smallest_coin_cents() -> int`; `record_close(session, tonight_tips: int, paid: int | None, user_id) -> dict` (paid None = legacy: all paid) — writes the four session columns and the PAID_AT_CLOSE / OWED_AT_CLOSE moves per the paying order
- Modify: `backend/app/api/cash_session.py`: `close_session` validates `tips_paid_cents` (rules above) after the existing count checks and calls `record_close` inside the same locked transaction; `_build_summary` uses the expected-cash rule above and returns `tips_pending_in_cents`, `tip_payout_cents` (now tonight + pending_in), `tips_paid_cents`, `tips_pending_after_cents`, and `tip_debt` `{floor_cents, bar_cents, kitchen_cents}` of pending_in for the close screen
- Create: `backend/tests/test_tip_debt.py` (Section 1); Modify: `ci_suite.txt` (append `test_tip_debt`)

**Interfaces:** Produces the service functions above and the summary keys; consumed by Tasks 2 and 3.

- [ ] **Step 1: Section 1 (failing)** — scratch-DB guard and helpers as `backend/tests/test_cash_entries.py`; turn `cash.count_by_denomination` on (restore in finally); fixture sessions the test owns (park and restore other OPEN sessions); tickets with tips inserted by SQL; closes via the real `POST /cash/close` with `count` / `drawer_left` / `tips_paid_cents`.

```python
# 1.1  migration 062: columns, table, constraints, index exist; 062 runs twice without error
# 1.2  split(1001, (30,40,30)) == (300, 400, 301); split_by_balance(100, (50,0,150)) == (25, 0, 75)
# 1.3  tips 300, drawer covers them, tips_paid_cents 300 -> pending_after 0, no moves, over/short 0
# 1.4  tips 300, drawer has 200 only, after-tips count empty, tips_paid_cents 200 -> OWED_AT_CLOSE 100
#      split by pct, tips_pending_after_cents 100, over/short 0 (no false surplus)
# 1.5  tips 300.40, tips_paid_cents 30000, after-tips count still has cash (unpaid 40 < smallest coin 50)
#      -> no debt, no refusal (centavos rule), recorded as fully paid
# 1.6  tips 300, paid 200 but after-tips count still has 100 -> 422 TIPS_UNPAID_WITH_CASH, session still OPEN
# 1.7  with debt 100, a legacy close (no count, switch off) -> pending_after 0, a PAID_AT_CLOSE move of 100
# 1.8  three nights: night 1 owes 100, night 2 owes 50 more (balance 150), night 3 pays 150 pending first
#      then its own tips -> balance 0; no area ever negative
# 1.9  debt created at pct (30,40,30), pct changed to (50,25,25), next close pays it -> PAID_AT_CLOSE per area
#      equals the old split (by balance), not the new pct
# 1.10 tips_paid_cents missing on a count close, -1, 'x', due+1 -> 422 field tips_paid_cents
# 1.11 summary of an open session: tip_payout_cents == tonight + pending_in, tips_pending_in_cents present
```

- [ ] **Step 2: Run, see it fail** · **Step 3: Implement** · **Step 4: Run, see it pass** (twice, and `--fresh`; plus `test_cash_entries` and `test_cash_handoff` stay green)
- [ ] **Step 5: Stage**

---

### Task 2: Owner payment, balance endpoint, analytics, email, template

**Files:**
- Modify: `backend/app/api/cash_session.py` (`GET /cash/tip-debt`, `POST /cash/tip-debt/payments`)
- Modify: `backend/app/analytics_views.py` (`v_bola8_flujo_caja`: subtract `COALESCE(s.tips_paid_cents, propinas_totales_cents + COALESCE(s.tips_pending_in_cents, 0))` instead of `propinas_totales_cents`; new columns only at the end; header formula updated)
- Modify: `backend/app/services/email_report_svc.py` (line "Propinas pendientes: $X (piso · barra · cocina)" when the balance > 0)
- Modify: `scripts/deploy/factory_template.sql` (TRUNCATE gains `tip_debt_moves`)
- Modify: `backend/tests/test_tip_debt.py` (Section 2)

- [ ] **Step 1: Section 2 (failing)**

```python
# 2.1  GET /cash/tip-debt as manager -> balance and areas, no 'moves'; as admin -> moves newest first
# 2.2  owner pays 60 of 150 (pin 8462, note) -> PAID_BY_OWNER split by balance, balance 90, audit row
# 2.3  owner pays 91 when balance is 90, or any amount when balance is 0 -> 422, nothing recorded
# 2.4  manager POST -> 403; wrong PIN -> 401 + TIP_DEBT_BAD_PIN
# 2.5  analytics parity: for the sessions of 1.4, 1.7 and 1.8 the view's over/short equals the POS cash_over_short_cents
# 2.6  email: balance > 0 -> line with the amount; 0 -> no line
# 2.7  factory_template.sql TRUNCATE list contains tip_debt_moves (style of test_cash_entries 1.13)
```

- [ ] **Step 2: Run, see it fail** · **Step 3: Implement** · **Step 4: Run, see it pass** · **Step 5: Stage**

---

### Task 3: Frontend

**Files:** `frontend/src/pages/manager/CashSessionPage.tsx`, `frontend/src/utils/printCashReconciliation.ts`, `frontend/src/i18n/es.ts`, `en.ts`

- Close: send `tips_paid_cents: tipsPaid` with the count close. The tips block shows "Incluye propinas pendientes de noches anteriores: $X" when `tips_pending_in_cents > 0`. When not covered, the text becomes `'No alcanza para pagar todas las propinas: faltan {{missing}}. Quedan como propinas pendientes y se pagan primero en el próximo cierre. Si el dueño pone efectivo, regístralo en "Entrada de efectivo" y vuelve a contar.'`. Show the server's 422 message.
- Owner (isAdmin) block "Propinas pendientes" on the Caja page (visible with the register open or closed): balance and piso / barra / cocina, the last moves, and "Pagar propinas pendientes" (amount, note, PIN via `ManagerPinDialog`, amount parsed with `pesosToCents`).
- History detail: "Propinas pendientes que entraron / pagadas / que quedaron" when not NULL.
- Printed corte: "- Pago de Propinas" uses `tips_paid_cents` when present; a line "Propinas pendientes: $X" when `tips_pending_after_cents > 0`.
- Strings in both language files.

- [ ] Strings · form and panel · close changes · history and print · **Build** `npm ci && npm run build` · **Stage**

---

### Task 5: Pay pending tips from the drawer; clear history (CJ addendum)

**Files:** `backend/app/models/cash_session.py`, `backend/migrations/sql/062_pending_tips.sql` (not merged anywhere yet, so it is edited in place), `backend/app/services/tip_debt_svc.py`, `backend/app/api/cash_session.py`, `backend/app/analytics_views.py`, `backend/tests/test_tip_debt.py` (Section 3), `frontend/src/components/PendingTipsPanel.tsx`, `frontend/src/pages/manager/CashSessionPage.tsx`, `frontend/src/utils/printCashReconciliation.ts`, `frontend/src/i18n/es.ts`, `en.ts`.

**Rules:**
- New move kind `PAID_FROM_DRAWER` (model CheckConstraint and 062's `ck_tip_debt_moves_kind`, same list in both): an owner payment taken from the open register; `session_id` = that register.
- `POST /cash/tip-debt/payments` gains `source`: `OUTSIDE` (default, unchanged: `PAID_BY_OWNER`, no session) or `DRAWER`. `DRAWER` with no OPEN register: 422 `{'error': 'NO_OPEN_SESSION', 'message': 'No hay caja abierta: este pago tiene que salir de fuera de la caja.'}`. Any other value: 422 `{'error': 'VALIDATION', 'field': 'source', 'message': 'Origen inválido.'}`. For `DRAWER`, lock order is the session row (`_lock_open_session`) then the ledger (`lock_ledger`), as the close does; if the register closed meanwhile, the same 422 `NO_OPEN_SESSION`. Audit row as today, with the source in `after`.
- `_build_summary`: `tips_debt_paid_from_drawer_cents` = −sum of this session's `PAID_FROM_DRAWER` moves; expected cash subtracts it (open and closed). The analytics view subtracts the same (parity).
- Screens: the pay form has a required choice "De la caja de hoy" / "De fuera (bolsa del dueño o caja fuerte)" ("De la caja" disabled when no register is open). Summary, history and printed corte show "- Propinas pendientes pagadas de la caja: $X" when > 0. History: "Propinas pendientes que quedaron" becomes "Quedaron pendientes al cerrar", and the detail shows "Saldo pendiente hoy: $X" from `GET /cash/tip-debt`.

- [ ] **Section 3 tests (failing first):** 3.1 DRAWER payment of 60 on an open register with debt 150 -> move PAID_FROM_DRAWER on that session, balance 90, expected cash of the open register drops by 60, view parity; 3.2 then closing that register: over/short 0 when the count is right, and record_close pays only the remaining 90 first; 3.3 DRAWER with no open register -> 422 NO_OPEN_SESSION, nothing recorded; 3.4 source 'BANK' -> 422 field source; 3.5 OUTSIDE unchanged (2.x stay green); 3.6 migration 062 re-run and `--fresh` still pass with the new kind.
- [ ] **Implement · GREEN (twice incl. --fresh; test_cash_entries, test_cash_handoff green) · frontend build · Stage.**

---

### Task 6: Open register projects the tips it can pay (CJ hand check)

**Files:** `backend/app/services/tip_debt_svc.py`, `backend/app/services/cash_count_svc.py`, `backend/app/api/cash_session.py`, `backend/app/analytics_views.py`, `backend/tests/test_tip_debt.py` (Section 4, and 1.11), `frontend/src/utils/printCashReconciliation.ts`, `frontend/src/pages/manager/CashSessionPage.tsx`, `frontend/src/i18n/es.ts`, `en.ts`.

**The rule.** While a register is open, the POS no longer assumes every tip due is paid. It projects what the close will pay: what the drawer should hold before tips, never more than is due and never less than 0, and unpaid tips below the smallest coin count as paid (the close's centavos rule). Expected cash on an open register subtracts that projection; closed registers and `tip_payout_cents` (the close screen pays from it) do not change. Only a count close (the "Contar la caja por billete y moneda" switch on and a currency with bills and coins) can leave tips pending, so without it the projection is the old rule: all due paid, nothing pending. The analytics view `v_bola8_flujo_caja` uses the same rule for open rows.

**Owner-only fields.** The open summary adds `tips_projected_paid_cents`, `tips_projected_pending_cents` and `tip_distribution_projected` (each area's projected pay and pending); they are null once closed. The owner's screen shows "Quedarán pendientes (estimado)", and the owner's printed corte and tip slip use the projection, marked as an estimate.

**Blind count.** The projection reveals the expected cash whenever the drawer cannot cover the tips, so the three fields are in `_BLIND_FIELDS`: a manager does not get them while the register is open, and keeps today's screen and printout.

**Same numbers as the close.** One pure function, `tip_debt_svc.allocate`, splits a close's tips (pending first by balance, then tonight's tips; tonight's unpaid part by percentage). `record_close` writes its moves from it and the open summary shows it, so the preview and the close cannot disagree (tests 4.2, 4.3, 4.7).

- [x] **Section 4 tests (failing first), 1.11 updated to the new rule · GREEN (twice incl. --fresh; test_cash_entries, test_cash_handoff green) · frontend build · Stage.**

---

### Task 4: Full checks, hand check, PR text

- [ ] Full backend suite on a fresh DB passes. Frontend build passes.
- [ ] Throwaway copy for CJ: three closes with little cash (switch on), see the debt grow, pay it on a richer night, owner pays part.
- [ ] PR description: high-risk areas; the switch requirement ("Contar la caja por billete y moneda" on); for Girish: the phone's close counts all tips as paid, `tip_payout_cents` now includes pending tips, and the app should send `tips_paid_cents` to carry tips over.
