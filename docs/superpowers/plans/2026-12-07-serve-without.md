# Servir sin (serve without an ingredient that ran out) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A dish whose only short ingredients are marked "Se puede quitar" can be sold without them, after staff ask the customer; the kitchen is told and those ingredients are not deducted.

**Architecture:** One new column on the recipe line (`insumos_base.can_omit`) and one on the order line (`ticket_line_items.omitted_items`). A small new service, `serve_without_svc`, owns the rule (what may be offered, what may be honoured, the note text). `add_item` asks it on a shortage and honours `serve_without` on resend; the stock engine skips omitted ingredients; `GET /inventory/stock-check` lists offerable dishes. The web POS reads both.

**Tech Stack:** Flask + SQLAlchemy + PostgreSQL; React + TypeScript + react-query + react-i18next; plain-script tests.

**Spec:** `docs/superpowers/specs/2026-12-07-serve-without-design.md` (approved by CJ 2026-12-07). Read it first.

## Global Constraints

- Schema only via `backend/migrations/sql/066_serve_without.sql`, guarded on `065`, listed in `manifest.txt`, BEGIN/COMMIT, own `schema_migrations` row; idempotent (`ADD COLUMN IF NOT EXISTS`).
- Existing recipe lines start `can_omit = false`: nothing changes until the owner ticks a box.
- `422 OUT_OF_STOCK` and `blocked_items` / `remaining_by_item` keep their current shape and meaning (the native waiter app reads them). Only fields are **added**.
- Do not change `mobile/`.
- Tests are plain scripts (`python -m tests.test_serve_without`), PASS/FAIL, refuse a non-`scratch` DB, pass on a fresh DB; add to `backend/tests/ci_suite.txt`.
- UI strings in both `frontend/src/i18n/es.ts` and `en.ts` under a new `serveWithout` key; Spanish primary.
- No business numbers (costs, prices, supplier names) in tests, fixtures or docs; tests create their own dish and ingredients with made-up names.
- High-risk areas touched (ticket add, stock deduction, migration): say so in the PR description.
- Exact strings: question title `Se acabó: {names}` when every short ingredient has 0 stock, else `No alcanza: {names}`; subtitle `Pregunta al cliente.`; buttons `Servir sin ellas` / `Cancelar`; menu line `Hoy sin: {names}`; recipe checkbox `Se puede quitar`; line note `sin cebolla, sin tomate` (names lower-cased, joined `", "`, each prefixed `sin `).

## Review Focus

1. **Same ingredient in the recipe (optional) and in a chosen modifier's rule** → must not be offered (leaving it out would skip the modifier's share too); the dish is blocked as today. Test in Task 3.
2. **Waiter typed a note and then chose Servir sin ellas** → note is `sin cebolla, sin tomate · <their note>`; the waiter's note is never lost. Test in Task 3.
3. **Someone restocks onion between the question and the tap** → `409 SERVE_WITHOUT_STALE`, nothing added; the POS retries the plain add once, which now succeeds with onion. Test in Task 3 (backend) and Task 6 (UI behaviour).
4. **Double tap on Servir sin ellas** → one line only: the button is disabled while the request is in flight. Task 6.
5. **Stock-check says "Hoy sin" but the add check finds a required ingredient short** (it can: modifiers, quantity > 1) → the add answers 422 without `can_serve_without` and the POS shows the existing "Sin stock" toast, no question. Test in Task 3.

---

### Task 1: Schema, models, recipe flag

**Files:**
- Create: `backend/migrations/sql/066_serve_without.sql`
- Modify: `backend/migrations/sql/manifest.txt` (append `066_serve_without`)
- Modify: `backend/app/models/inventory.py` (`InsumoBase`, ~line 240)
- Modify: `backend/app/models/ticket.py` (`TicketLineItem`, ~line 228 and `to_dict` ~line 278)
- Modify: `backend/app/api/inventory.py` (`POST /insumos-base`, ~line 1330-1410)
- Create: `backend/tests/test_serve_without.py`
- Modify: `backend/tests/ci_suite.txt` (append `test_serve_without`)

**Interfaces:**
- Produces: `InsumoBase.can_omit: bool` (`to_dict()['can_omit']`); `TicketLineItem.omitted_items: list[dict] | None` with items `{'inventory_item_id': str, 'name': str}` (`to_dict()['omitted_items']`, `[]` when None).
- Produces: `POST /inventory/insumos-base` accepts optional `can_omit: bool`.
- Produces (test file skeleton used by later tasks): `check()`, an admin auth header `H`, an open cash session, and a helper `make_dish(lines: list[tuple[name, recipe_qty, stock, can_omit]]) -> (menu_item_id, {name: inventory_item_id})` that creates a KITCHEN category, the dish, its inventory items (unit `pieza`) and recipe lines; and `open_ticket() -> ticket_id` on a tableless/express ticket.

- [ ] **Step 1: Write the failing tests** (section "1." of `test_serve_without.py`, header/refusal copied from `test_requested_bill_table.py`)
  - `1a` after `apply`, `insumos_base.can_omit` and `ticket_line_items.omitted_items` exist (`information_schema.columns`).
  - `1b` POST `/inventory/insumos-base` with `can_omit: true` → 200/201 and `can_omit is True`; GET `/inventory/insumos-base/<dish>` returns it.
  - `1c` POST the same link again **without** `can_omit` (quantity changed) → `can_omit` still `True`.
  - `1d` POST with `can_omit: false` → `False`. A brand-new link without the field → `False`.
  - `1e` `schema_migrations` has `066`.
- [ ] **Step 2: Run, expect FAIL** — `docker run --rm --entrypoint bash --network billar-pos_billiardbar_net -v "$PWD:/repo" -w /repo/backend -e DATABASE_URL="$BASE/billar_ci_scratch" billar-pos-backend -c "python -m tests.test_serve_without"` (fresh scratch DB as in `scripts/ci/run_backend_tests.sh`). Expected: FAIL on 1a.
- [ ] **Step 3: Implement**
  - Migration: `ALTER TABLE insumos_base ADD COLUMN IF NOT EXISTS can_omit BOOLEAN NOT NULL DEFAULT false;` `ALTER TABLE ticket_line_items ADD COLUMN IF NOT EXISTS omitted_items JSONB;` guard `_applied('065')`, row `('066','serve_without', …)`.
  - Models: `can_omit = db.Column(db.Boolean, nullable=False, default=False, server_default=db.text('false'))`; `omitted_items = db.Column(db.JSON, nullable=True)` (server_default so a fresh `create_all` matches the migration).
  - Endpoint: `can_omit = data.get('can_omit')`; on update set it only when the key is present (`'can_omit' in data`); on create `bool(can_omit)`. Apply to all three branches (update, create, race-update). Docstring body line gains `can_omit?`.
- [ ] **Step 4: Run, expect PASS** (same command).
- [ ] **Step 5: Commit** `git add backend/migrations/sql/066_serve_without.sql backend/migrations/sql/manifest.txt backend/app/models/inventory.py backend/app/models/ticket.py backend/app/api/inventory.py backend/tests/test_serve_without.py backend/tests/ci_suite.txt && git commit -m "Serve without: can_omit on recipe lines, omitted_items on order lines (066)"`

### Task 2: Stock engine leaves omitted ingredients out

**Files:**
- Modify: `backend/app/services/inventory_svc.py` (`_needed_for` ~577, `check_stock_for_item` ~627, `consume_for_line_item` ~684)
- Modify: `backend/app/services/ticket_ops_svc.py` (partial move, ~line 68)
- Test: `backend/tests/test_serve_without.py` (section 2)

**Interfaces:**
- Consumes: `TicketLineItem.omitted_items` (Task 1).
- Produces: `_needed_for(menu_item_id, modifiers_data, quantity=1, omit_ids: frozenset[str] = frozenset()) -> dict`; `check_stock_for_item(menu_item, modifiers_data, quantity=1, performed_by=None, reference_id=None, omit_ids: frozenset[str] = frozenset()) -> list`, each shortage dict gains `'inventory_item_id': str`.
- Produces: `omitted_ids(line_item) -> frozenset[str]` in `inventory_svc` (ids from `line_item.omitted_items or []`).

- [ ] **Step 1: Write the failing tests** (build lines directly with the ORM + `consume_for_line_item`, no HTTP)
  - `2a` `check_stock_for_item(dish, [], 1, omit_ids={onion})` with onion stock 0 → `[]`; without `omit_ids` → one shortage whose `inventory_item_id == onion`.
  - `2b` a line with `omitted_items=[{onion}]`, quantity 1, consumed → bun and sausage stock down by recipe qty; onion stock unchanged; no `inventory_movements` row and no `sale_item_costs` row for onion with that `reference_id` / `ticket_line_item_id`.
  - `2c` `consume_for_line_item(line, user, units=1)` again (quantity increase) → onion still untouched.
  - `2d` `reverse_for_line_item(line, user)` → bun/sausage come back; onion unchanged.
  - `2e` `ticket_ops_svc` partial move of 1 of 2 units → the new line's `omitted_items == ` the old line's.
- [ ] **Step 2: Run, expect FAIL** (2a: unexpected keyword `omit_ids`).
- [ ] **Step 3: Implement** — `_needed_for` skips `InsumoBase` rows whose `inventory_item_id in omit_ids` (modifier rules are never skipped); `check_stock_for_item` passes `omit_ids` through and adds `inventory_item_id` to every shortage dict (the `[missing]` one too); `consume_for_line_item` skips recipe rows in `omitted_ids(line_item)`; partial move copies `omitted_items=item.omitted_items`.
- [ ] **Step 4: Run, expect PASS** (sections 1-2).
- [ ] **Step 5: Commit** `"Serve without: stock engine skips omitted ingredients"`

### Task 3: The rule and `POST /tickets/<id>/items`

**Files:**
- Create: `backend/app/services/serve_without_svc.py`
- Modify: `backend/app/api/tickets.py` (`add_item`, ~lines 519-560)
- Test: `backend/tests/test_serve_without.py` (section 3)

**Interfaces:**
- Consumes: `check_stock_for_item(..., omit_ids=)` and shortage `inventory_item_id` (Task 2); `InsumoBase.can_omit` (Task 1).
- Produces in `serve_without_svc`:
  - `offer(menu_item_id: str, modifiers_data: list, shortages: list[dict]) -> list[dict] | None` — `[{'inventory_item_id', 'name', 'available'}]` when **every** shortage is a `can_omit` recipe line of the dish and none of those ingredients appears in a `ModifierInventoryRule` of a chosen modifier; else `None`.
  - `validate(menu_item_id: str, modifiers_data: list, quantity: int, ids: list[str]) -> list[dict] | None` — the `{'inventory_item_id','name'}` list to omit, or `None` if any id is not a `can_omit` line of the dish, is used by a chosen modifier, or is **not short** for `recipe_qty * quantity` (read the row `with_for_update()`).
  - `note(names: list[str], user_note: str | None) -> str` — `"sin a, sin b"` + (`" · " + user_note` when given).
- Produces on the wire: request field `serve_without: list[str]`; `422 OUT_OF_STOCK` gains `can_serve_without: [{inventory_item_id, name, available}]` only when `offer()` returns a list; `409 {'error': 'SERVE_WITHOUT_STALE', 'message': 'Ya hay existencias de algo que ibas a quitar; vuelve a agregar el platillo.'}`; 201 body includes `omitted_items`.

- [ ] **Step 1: Write the failing tests** (via HTTP, hot-dog-like test dish: bun required, sausage required, onion optional, tomato optional)
  - `3a` onion + tomato at 0 → 422 `OUT_OF_STOCK`, `shortages` as before, `can_serve_without` names exactly onion and tomato with `available == 0`.
  - `3b` sausage also 0 → 422 without `can_serve_without`.
  - `3c` resend with `serve_without: [onion, tomato]`, `notes: "bien dorado"` → 201; line `notes == "sin <onion>, sin <tomato> · bien dorado"` (lower-cased names); `omitted_items` has both; bun/sausage deducted; no movement for onion/tomato.
  - `3d` `serve_without: [bun]` (required) → 409 `SERVE_WITHOUT_STALE`, no new line, ticket version unchanged.
  - `3e` restock onion to plenty, resend `serve_without: [onion, tomato]` → 409, nothing added.
  - `3f` quantity 2 with onion stock = 1 recipe portion → 422 with onion `available > 0` in `can_serve_without`; resend → 201, onion stock unchanged.
  - `3g` the dish has a modifier whose inventory rule uses onion; choose it with onion at 0 → 422 without `can_serve_without` (Review Focus 1).
  - `3h` a dish with no `can_omit` lines and an ingredient at 0 → response body identical in keys to today (`error`, `message`, `shortages`), no `can_serve_without`.
- [ ] **Step 2: Run, expect FAIL** (3a: no `can_serve_without`).
- [ ] **Step 3: Implement** in `add_item`: read and type-check `serve_without` (list of str, else 422 `VALIDATION`); when non-empty call `validate()` before the stock check → `None` ⇒ rollback + 409; pass `omit_ids=frozenset(ids)` to `check_stock_for_item`; on shortages rollback and add `can_serve_without` when `offer()` returns a list; when creating the line set `notes=note(names, data.get('notes'))` and `omitted_items=` the validated list (only when non-empty). Audit row unchanged (it already dumps `to_dict()`).
- [ ] **Step 4: Run, expect PASS** (sections 1-3).
- [ ] **Step 5: Commit** `"Serve without: add_item offers and honours leaving optional ingredients out"`

### Task 4: `GET /inventory/stock-check` lists offerable dishes

**Files:**
- Modify: `backend/app/api/inventory.py` (`stock_check`, ~line 978)
- Test: `backend/tests/test_serve_without.py` (section 4)

**Interfaces:**
- Produces: response field `serve_without: {menu_item_id: [ingredient name, ...]}` — dishes in `blocked_items` whose short recipe lines (quantity 1, same rule as today: `stock < recipe qty`) are all `can_omit`. `blocked_items`, `remaining_by_item` unchanged.

- [ ] **Step 1: Write the failing tests**
  - `4a` onion/tomato 0 → dish in `blocked_items` **and** `serve_without[dish] == [onion, tomato]` (sorted by name).
  - `4b` sausage 0 too → dish in `blocked_items`, not in `serve_without`.
  - `4c` all in stock → dish in neither.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** inside the existing `blocked_items` loop: collect all short lines per dish instead of `break`; a dish is blocked as today if any is short; add to `serve_without` when every short line has `can_omit`.
- [ ] **Step 4: Run the whole CI suite, expect all modules PASS** — `docker run --rm --entrypoint bash --network billar-pos_billiardbar_net -v "$PWD:/repo" -w /repo -e DATABASE_URL="$BASE/billar_ci_scratch" billar-pos-backend -c "scripts/ci/run_backend_tests.sh"` → `All 31 backend CI tests passed`.
- [ ] **Step 5: Commit** `"Serve without: stock-check lists dishes that can be served without"`

### Task 5: Recipe editor checkbox

**Files:**
- Modify: `frontend/src/pages/manager/MenuManagementPage.tsx` (recipe rows ~line 458-480)
- Modify: `frontend/src/i18n/es.ts`, `frontend/src/i18n/en.ts` (new `serveWithout` block)

**Interfaces:**
- Consumes: `can_omit` on `GET /inventory/insumos-base/<id>` rows; `POST /inventory/insumos-base` with `{menu_item_id, inventory_item_id, quantity, can_omit}` (Task 1).
- Produces: i18n keys `serveWithout.canOmit` ("Se puede quitar" / "Can be left out"), `serveWithout.canOmitHint` ("Si se acaba, se puede servir sin esto (preguntando al cliente)" / "If it runs out, the dish can be served without it (ask the customer)").

- [ ] **Step 1:** Add a checkbox per recipe row labelled `t('serveWithout.canOmit')` (title = hint). On change, POST the link with the row's current `quantity` and the new `can_omit`; replace the row with the response; toast on error and revert.
- [ ] **Step 2:** Change the section header "Insumos base (siempre se descuentan)" only if it now misleads: make it `Insumos base` + hint line from i18n (`serveWithout.recipeHeaderHint`: "Se descuentan siempre, salvo los que se quiten porque se acabaron").
- [ ] **Step 3: Verify** `cd frontend && npm run build` → exit 0, no type errors.
- [ ] **Step 4: Commit** `"Serve without: 'Se puede quitar' checkbox in the recipe editor"`

### Task 6: Order screen — "Hoy sin" and the question

**Files:**
- Create: `frontend/src/components/ServeWithoutDialog.tsx`
- Modify: `frontend/src/components/AddItemModal.tsx` (stock-check reading ~line 39-49, item grid ~line 160-185, `handleAddItem` ~line 98-125)
- Modify: `frontend/src/i18n/es.ts`, `en.ts`

**Interfaces:**
- Consumes: `stockCheck.serve_without` (Task 4); `422.can_serve_without`, `409 SERVE_WITHOUT_STALE`, request field `serve_without` (Task 3).
- Produces: `ServeWithoutDialog({ items: {inventory_item_id: string; name: string; available: number}[]; busy: boolean; onConfirm(): void; onCancel(): void })`.
- i18n keys: `serveWithout.soldOut` ("Se acabó: {{names}}" / "Sold out: {{names}}"), `serveWithout.notEnough` ("No alcanza: {{names}}" / "Not enough: {{names}}"), `serveWithout.ask` ("Pregunta al cliente." / "Ask the customer."), `serveWithout.confirm` ("Servir sin ellas" / "Serve without them"), `serveWithout.cancel` ("Cancelar" / "Cancel"), `serveWithout.todayWithout` ("Hoy sin: {{names}}" / "Today without: {{names}}"), `serveWithout.added` ("{{name}} añadido sin {{names}}" / "{{name}} added without {{names}}").

- [ ] **Step 1: Menu grid.** `const serveWithout: Record<string,string[]> = stockCheck?.serve_without ?? {}`. A dish in `serveWithout` is **not** `oos` (even though it is in `blockedItems` / `remainingByItem` 0); show `t('serveWithout.todayWithout', {names: list.join(', ').toLowerCase()})` in amber under the name instead of the remaining count.
- [ ] **Step 2: Add flow.** Factor the POST body into one function `postItem(serveWithoutIds?: string[])`. On 422 with `can_serve_without` → open `ServeWithoutDialog` (title `soldOut` when every `available === 0`, else `notEnough`). Confirm → `postItem(ids)` with the dialog's `busy` = `loading` (button disabled while in flight: Review Focus 4). On 409 `SERVE_WITHOUT_STALE` → call `postItem()` once without ids (its own 422 handling applies again). Cancel → close, nothing sent. 422 without `can_serve_without` → existing "Sin stock" toast, unchanged.
- [ ] **Step 3: Phone layout.** Dialog is a bottom sheet on small screens like the modal itself (`items-end sm:items-center`), buttons full-width, min height 44px.
- [ ] **Step 4: Verify** `cd frontend && npm run build` → exit 0. Then run the app locally (`run` skill) against a scratch-seeded dish with onion at 0, at a phone-sized viewport: dish shows "Hoy sin: …", tapping asks, confirming adds the line with note "sin …", the kitchen screen shows the note.
- [ ] **Step 5: Commit** `"Serve without: 'Hoy sin' on the menu and the ask-the-customer dialog"`

### Task 7: Ship-ready

- [ ] **Step 1:** Full backend CI (Task 4 Step 4 command) and `cd frontend && npm ci && npm run build` both pass.
- [ ] **Step 2:** Check against the spec with `superpowers:verification-before-completion`; fix gaps.
- [ ] **Step 3:** Push the branch and open the PR **only on CJ's word**. PR description: links the spec and this plan; calls out high-risk areas (migration 066, `add_item`, stock deduction); says the native waiter app is unchanged; owner action after install: tick "Se puede quitar" on the lines that can be left out (e.g. onion and tomato on hot dogs and burgers).
- [ ] **Step 4:** Merge, release and promote to the bar **only on CJ's word**, as with PRs #20-#23.
