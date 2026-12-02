# frequenteasy Loyalty Rewards in the POS — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A manager types a frequenteasy PIN on an open ticket; the POS confirms the customer and reward with frequenteasy, applies the reward's discount once, consumes it at close and gives it back on any path that does not use it; outages apply it unconfirmed and confirm later.

**Architecture:** New `loyalty_client` (HTTP to frequenteasy), `loyalty_svc` (links, PIN, discount math, lifecycle, outbox) and `api/loyalty.py`. Reward discounts live in a new `ticket_loyalty_redemptions` table and enter totals through one hook in `Ticket.recalculate_totals`; free-minute rewards through one hook in `promotion_svc.free_seconds_for_session`. Calls that must not block the bar (`consumir`, `liberar`, offline confirmation) go to a `loyalty_outbox` table processed by a job in the existing `scheduler` container.

**Tech Stack:** Flask, SQLAlchemy, PostgreSQL (SQL migration 060), `requests` (already pinned), APScheduler (already pinned), React + TypeScript + react-query + axios client, i18n es/en.

**Spec:** `docs/superpowers/specs/2026-12-02-frequenteasy-loyalty-design.md` (approved by CJ 2026-12-02). Read it before any task.

## Global Constraints

- Branch `feat/loyalty-frequenteasy` in worktree `/Users/cjcastro/devops/billar-pos-loyalty`, from `origin/main` after licensing (#14) is merged. Stage only; CJ commits/merges on his word.
- Never touch `mobile/` or the `jpicos2101/pagina-bola8` repository. No network calls to any real frequenteasy in tests or trials.
- Off by default: `loyalty.enabled` absent/false ⇒ every loyalty route except the owner settings returns 409 `LOYALTY_DISABLED`, and no hook changes any total.
- Money in integer cents. Schema only through `backend/migrations/sql/060_loyalty.sql` listed in `manifest.txt`, same shape as `059_delivery_apps.sql` (guard `_applied('059')`, BEGIN/COMMIT, `schema_migrations` row, `RAISE NOTICE '060_loyalty: OK'`). New models imported in `backend/app/__init__.py` init-db (:150-161) so `db.create_all()` matches the migration.
- Roles: owner = `ADMIN` (pattern `_is_owner()` in `backend/app/api/license.py:70`); PIN entry = `MANAGER` or `ADMIN` from the DB user row, never a waiter.
- The API key is never returned by any endpoint, never in `ticket.to_dict()`, logs, audit `before/after`, socket events or exports. `GET /settings/loyalty.api_key` → 403; `PUT|PATCH /settings/loyalty.*` → 403 `FORBIDDEN` "La lealtad se configura en Configuración → Lealtad." (same place as the `license.` refusal, `backend/app/api/settings.py:48`).
- HTTP timeout to frequenteasy: 4 seconds (connect + read). Header `Authorization: Bearer <key>`. JSON errors `{"error","message"}`.
- Spanish UI strings exactly as in the spec; every string in both `frontend/src/i18n/es.ts` and `en.ts`.
- Tests: plain scripts (`check(label, cond)` + `N passed, M failed` + exit code), refuse to run unless the DB name contains `scratch`, fakes by swapping module attributes; new modules added to `backend/tests/ci_suite.txt`. Test command for a task (fresh scratch DB, from the worktree):
  ```
  (cd /Users/cjcastro/devops/billar-pos && docker compose exec -T postgres psql -U billiard -d postgres -qc "DROP DATABASE IF EXISTS billar_scratch_loy" -c "CREATE DATABASE billar_scratch_loy")
  docker run --rm --network billar-pos_billiardbar_net -v /Users/cjcastro/devops/billar-pos-loyalty:/repo -w /repo -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e DATABASE_URL=postgresql://billiard:billiard_secret@postgres:5432/billar_scratch_loy --entrypoint bash billar-pos-backend -c "pip install -q --disable-pip-version-check --target /tmp/pydeps cryptography==43.0.3 && cd backend && export PYTHONPATH=/tmp/pydeps FLASK_APP=wsgi.py && flask init-db && python seed.py && flask apply-migrations --strict && python -m tests.<module>"
  ```
  Full suite: same container with `scripts/ci/run_backend_tests.sh`. Never touch the dev DB `billiardbar`; drop the scratch DB after use.
- High-risk areas touched (call out in the PR): migration, `Ticket.recalculate_totals`, free pool time, ticket close/cancel/force-close/clean-ghosts/void-timer, settings API, `factory_template.sql`, scheduler. Never weaken an existing test.

## Review Focus

1. A ticket with two PINs for the same "1 cerveza gratis" and only one beer on it: exactly one discount; the second reward waits ("Agrega el producto…") and is given back at close if still unused. → Task 3 test 3.6.
2. The rewarded beer is moved to another ticket (move-items) or voided: the discount leaves with it, never duplicates, and the reward waits on its own ticket. → Task 4 test 4.5.
3. frequenteasy answers 500 / times out at close: the ticket closes immediately, the `consumir` sits in the outbox and is sent by the job later. → Task 4 test 4.2.
4. A waiter (or any user via the old "accept promotion" route or the generic settings API) tries to get a reward or read the key: refused. → Task 5 tests 5.3, 5.8.
5. Owner edits a reward link after it was applied to an open ticket: the applied redemption keeps its snapshot (no surprise change of price). → Task 3 test 3.9.

---

### Task 1: Schema, models, settings guard, factory template

**Files:**
- Create: `backend/migrations/sql/060_loyalty.sql`; `backend/app/models/loyalty.py`; `backend/tests/test_loyalty_core.py` (section 1)
- Modify: `backend/migrations/sql/manifest.txt`; `backend/app/__init__.py` (model import for init-db); `backend/app/models/ticket.py` (relationship only); `backend/app/api/settings.py`; `scripts/deploy/factory_template.sql`; `backend/tests/ci_suite.txt`

**Interfaces — Produces:**
- `LoyaltyRewardLink` (`loyalty_reward_links`): `reward_id` String(64) PK (frequenteasy id), `title` String(200), `kind` String(12) in `PRODUCT|POOL|BILL`, `pct` Integer NULL (1-100), `amount_cents` Integer NULL, `cap_cents` Integer NULL, `free_minutes` Integer NULL, `item_ids` Text NULL (JSON list of menu item ids), `category_id` String(36) NULL FK menu_categories, `updated_at`. CHECK: exactly the fields its kind needs (PRODUCT: (pct XOR amount_cents) AND (item_ids OR category_id); POOL: free_minutes 1-600; BILL: pct XOR amount_cents, cap_cents ≥ 0).
- `TicketLoyaltyRedemption` (`ticket_loyalty_redemptions`): `id` uuid PK, `ticket_id` FK tickets NOT NULL indexed, `canje_id` String(64) NULL (NULL while offline-unconfirmed), `pin` String(6) NOT NULL, `customer_name` String(200), `reward_id` String(64), `reward_title` String(200), `kind` + `pct` + `amount_cents` + `cap_cents` + `free_minutes` + `item_ids` + `category_id` (snapshot of the link at apply time), `target_line_item_id` FK ticket_line_items NULL, `discount_cents` Integer NOT NULL default 0, `pool_saved_cents` Integer NOT NULL default 0, `status` String(12) in `LINKED|UNCONFIRMED|CONSUMED|RELEASED|REVIEW`, `review_reason` Text NULL, `created_by` FK users, `created_at`, `closed_at` NULL. UNIQUE partial index on `canje_id` WHERE status IN ('LINKED','UNCONFIRMED','CONSUMED','REVIEW') AND canje_id IS NOT NULL.
- `LoyaltyOutbox` (`loyalty_outbox`): `id` bigserial, `redemption_id` FK, `action` String(10) in `consume|release|confirm`, `attempts` int, `next_attempt_at` timestamptz, `last_error` Text, `done_at` timestamptz NULL, `created_at`.
- `Ticket.loyalty_redemptions` relationship (lazy='select', order by created_at).
- Settings keys: `loyalty.enabled`, `loyalty.base_url`, `loyalty.api_key`, `loyalty.rewards_cache` (JSON list from the last successful `GET /recompensas`).

- [ ] **Step 1: Write failing tests** in `test_loyalty_core.py` section 1: `1.1` the three tables exist with the CHECKs (insert a PRODUCT link without item_ids/category → IntegrityError); `1.2` two active redemptions with the same canje_id → IntegrityError, but a RELEASED one plus a LINKED one with the same canje_id → OK; `1.3` `GET /api/v1/settings/loyalty.api_key` as ADMIN → 403; `PUT /api/v1/settings/loyalty.enabled` as ADMIN → 403 with the message above; `1.4` `schema_migrations` has version '060'; `1.5` `factory_template.sql` text contains `DELETE FROM settings WHERE key LIKE 'loyalty.%'` and the three tables in its TRUNCATE list.
- [ ] **Step 2: Run** (test command, module `test_loyalty_core`). Expected: FAIL (tables missing).
- [ ] **Step 3: Implement** migration 060 (shape of 059), models, init-db import, relationship, settings guards (refuse before the role check, like `license.`), factory template (DELETE + TRUNCATE + an assertion like :135-136), add `test_loyalty_core` to `ci_suite.txt`.
- [ ] **Step 4: Run** the module, then `apply-migrations --strict` twice on the same DB (idempotent). Expected: `N passed, 0 failed`.
- [ ] **Step 5: Stage** (`git add`), no commit.

### Task 2: frequenteasy HTTP client and fake server

**Files:**
- Create: `backend/app/services/loyalty_client.py`; `backend/app/dev/fake_frequenteasy.py` (Flask app factory, in-memory, follows the spec's contract); `backend/tests/test_loyalty_client.py`
- Modify: `backend/tests/ci_suite.txt`

**Interfaces — Produces:**
- `class FrequenteasyDown(Exception)` — network error, timeout, 5xx, invalid JSON.
- `class FrequenteasyError(Exception)` with `.status: int`, `.code: str`, `.message: str` — any 4xx with the contract's JSON.
- `Client(base_url: str, api_key: str, timeout: float = 4.0)` with `rewards() -> list[dict]` (`id,titulo,activa`), `lookup(pin: str) -> dict` (`id,pin,estado,cliente{nombre},recompensa{id,titulo}`), `apply(canje_id: str, ref: str) -> dict`, `release(canje_id: str) -> dict`, `consume(canje_id: str) -> dict`. Paths exactly: `GET /recompensas`, `GET /canjes/por-pin/{pin}`, `POST /canjes/{id}/aplicar` body `{"referenciaExterna": ref}`, `POST /canjes/{id}/liberar`, `POST /canjes/{id}/consumir`.
- `client_from_settings() -> Client` (reads `loyalty.base_url`/`loyalty.api_key`; raises `FrequenteasyError(0,'NO_CONFIGURADO',...)` when either is empty).
- `fake_frequenteasy.create_app(api_key: str) -> Flask` with helpers `add_reward(id,titulo)`, `add_canje(pin, reward_id, nombre, estado='pendiente') -> canje_id`, `state(canje_id) -> str`, and switches `fail_mode in (None,'500','slow','down')`. States and errors exactly as the spec's contract (401 bad key, 404 PIN_NO_ENCONTRADO, 409 YA_APLICADO / NO_PENDIENTE, idempotent aplicar/liberar/consumir, 429 after 10 bad PINs per minute).

- [ ] **Step 1: Write failing tests** (`test_loyalty_client.py`, runs the fake with `werkzeug.serving.make_server('127.0.0.1', 0, app)` in a thread): `2.1` rewards list; `2.2` lookup ok returns cliente.nombre and recompensa.titulo; `2.3` bad PIN → FrequenteasyError code `PIN_NO_ENCONTRADO`, status 404; `2.4` bad key → status 401; `2.5` aplicar twice same ref → both ok; different ref → `YA_APLICADO`; `2.6` liberar then state `pendiente`; consumir then liberar → 409; `2.7` fail_mode '500' → FrequenteasyDown; 'slow' (sleep 6 s) → FrequenteasyDown within ≤ 5 s; 'down' (server stopped) → FrequenteasyDown; `2.8` the key never appears in `str()` of any exception or in `repr(Client)`.
- [ ] **Step 2: Run** → FAIL (module missing).
- [ ] **Step 3: Implement** with `requests.Session`; no retries inside the client.
- [ ] **Step 4: Run** → all pass. **Step 5: Stage.**

### Task 3: Reward links, PIN apply, discount math

**Files:**
- Create: `backend/app/services/loyalty_svc.py`
- Modify: `backend/app/models/ticket.py` (`recalculate_totals` hook, `to_dict` adds `loyalty_redemptions`); `backend/app/services/promotion_svc.py` (`free_seconds_for_session` adds loyalty seconds); `backend/tests/test_loyalty_core.py` (section 3)

**Interfaces — Consumes:** Task 1 models; Task 2 `client_from_settings`, errors. **Produces:**
- `class LoyaltyRefusal(Exception)` with `.code`, `.message` (Spanish). Codes and messages:
  `LOYALTY_DISABLED`; `PIN_INVALIDO` "El PIN debe tener 6 dígitos."; `PIN_NO_ENCONTRADO` "No existe ese PIN."; `YA_APLICADO` "Ese PIN ya está aplicado en otra cuenta."; `NO_PENDIENTE` "Ese canje venció o fue cancelado."; `SIN_LIGAR` "Liga esta recompensa en Configuración → Lealtad."; `NO_DISPONIBLE` "No hay disponible: {producto}."; `TICKET_NO_ADMITE` "Las cuentas de entrega y de personal no aceptan recompensas."; `SIN_MESA` "Esta recompensa es de tiempo de billar y la cuenta no tiene mesa."; `TICKET_NOT_OPEN`; `FRECUENTEASY_NO_RESPONDE` "frequenteasy no responde.".
- `is_enabled() -> bool`; `get_links() -> list[LoyaltyRewardLink]`; `save_link(reward_id, title, kind, **params) -> LoyaltyRewardLink` (validates per kind; raises `LoyaltyRefusal('LINK_INVALIDO', ...)`); `delete_link(reward_id)`.
- `lookup_pin(ticket, pin) -> dict` → `{canje_id, customer_name, reward_id, reward_title, link: dict|None, available: bool, refusal: {code,message}|None}` (calls frequenteasy; raises `LoyaltyRefusal('FRECUENTEASY_NO_RESPONDE')` on `FrequenteasyDown`).
- `apply_pin(ticket, pin, user_id) -> TicketLoyaltyRedemption` (online: lookup, checks, `aplicar` with ref = ticket.id, insert LINKED with snapshot, recalc, audit `LOYALTY_APPLIED`).
- `apply_offline(ticket, pin, reward_id, user_id) -> TicketLoyaltyRedemption` (manager-only at API; uses `loyalty.rewards_cache` + link; status UNCONFIRMED; enqueues `confirm`; audit `LOYALTY_APPLIED_OFFLINE`).
- `choose_target(redemption, line_item_id)`; `refresh_discounts(ticket) -> None` (recomputes `discount_cents`/target for LINKED and UNCONFIRMED only; CONSUMED/RELEASED/REVIEW are frozen).
- `pool_seconds_for_ticket(ticket) -> int` (sum of `free_minutes*60` of POOL redemptions in LINKED/UNCONFIRMED/CONSUMED).
- Availability rules (checked at apply): ticket OPEN; ticket_type not DELIVERY/STAFF; POOL needs `resource.type=='POOL_TABLE'`; PRODUCT needs at least one eligible `MenuItem.is_active` whose `inventory_svc.check_stock_for_item(item, [], quantity=1)` returns no shortage.
- Discount rules (`refresh_discounts`, in redemption `created_at` order):
  - PRODUCT: candidate units = live lines whose menu item is in `item_ids` or `category_id`; a line with quantity q can carry at most q redemptions; keep the current target if still valid, else the earliest-added free unit; unit value = `comp_svc.line_value_cents(line) // line.quantity` minus that line's per-unit `LineItemPromotion` discount; discount = `min(unit_value, unit_value*pct//100 or amount_cents)`; none ⇒ target NULL, discount 0.
  - BILL: base = subtotal − line-promotion discounts (food and drinks, never pool); discount = `pct`: `min(cap_cents, base*pct//100)`; amount: `min(amount_cents, base)`; applied before the manual %.
  - POOL: `discount_cents` 0; free seconds via `pool_seconds_for_ticket` added in `free_seconds_for_session` to the earliest session of the ticket (single grant per ticket).
- `recalculate_totals` calls `loyalty_svc.refresh_discounts(self)` first only when `self.loyalty_redemptions` is non-empty (local import), then adds the sum of `discount_cents` of LINKED/UNCONFIRMED/CONSUMED redemptions to `discount_cents`; the manual % is computed on `subtotal − promo − loyalty` (unchanged when there are no redemptions — existing totals tests must stay green).

- [ ] **Step 1: Write failing tests** (section 3, frequenteasy faked by swapping `loyalty_client.client_from_settings` to return a fake Client object): `3.1` disabled ⇒ apply raises `LOYALTY_DISABLED`, totals unchanged; `3.2` happy path "1 cerveza gratis" (PRODUCT 100%) with a beer on the ticket ⇒ LINKED, discount = beer price, total reduced, fake saw `aplicar` with ref = ticket.id; `3.3` each refusal code above, and in every refusal case the fake saw no `aplicar`; `3.4` PRODUCT before the beer is added ⇒ discount 0, then add beer ⇒ discount applies; `3.5` amount reward "$30 en cóctel" on a $25 cocktail ⇒ discount 2500; `3.6` two PINs same reward, one beer ⇒ one discount; add second beer ⇒ two; `3.7` BILL 10% cap $50 on $800 food + pool ⇒ discount 5000 and pool untouched; with manual 10% also ⇒ manual taken on the reduced base; `3.8` POOL 30 min on a pool ticket ⇒ pool charge equals charge with 30 extra free minutes; on an EXPRESS ticket ⇒ `SIN_MESA`; `3.9` editing the link after apply does not change the applied discount; `3.10` offline apply ⇒ UNCONFIRMED, discount applied, outbox row `confirm`; `3.11` `to_dict()['loyalty_redemptions']` has customer_name, reward_title, status, discount_cents and no key/pin beyond the last 2 digits (`pin_hint`).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** this module and `tests.test_promotions*`/`test_tickets*` modules listed in `ci_suite.txt` (whole suite) → all pass. **Step 5: Stage.**

### Task 4: Lifecycle hooks, outbox and scheduler job

**Files:**
- Modify: `backend/app/services/loyalty_svc.py`; `backend/app/api/tickets.py` (close :1018, cancel :1348, force-close :1770, clean-ghosts :1819, void-timer :1393, reopen :1576 untouched but tested, move-items :2220, void item :611); `backend/scheduler.py`; `backend/tests/test_loyalty_core.py` (section 4)

**Interfaces — Produces:**
- `on_ticket_closed(ticket) -> list[str]` — called just before the close commit in `close_ticket`: LINKED/UNCONFIRMED with a used discount (PRODUCT target, BILL > 0, POOL saved > 0) ⇒ CONSUMED (`closed_at`, POOL stores `pool_saved_cents` = charge without grant − charge with grant), enqueue `consume` (LINKED) — UNCONFIRMED stays queued on `confirm`, which consumes after applying; unused ⇒ RELEASED + enqueue `release`. Returns the Spanish warnings `"La recompensa de {nombre} no se usó: se regresó al cliente."` for the close response (`loyalty_warnings`).
- `on_ticket_dropped(ticket, reason: str)` — cancel, force-close, clean-ghosts, void-timer when it CLOSES the ticket: every LINKED ⇒ RELEASED + enqueue `release`; UNCONFIRMED ⇒ RELEASED, its `confirm` row marked done (no call). Never on void-timer when the ticket becomes EXPRESS.
- `release_redemption(redemption, user_id)` — manager removes the reward line (open ticket only).
- `process_outbox(now=None, limit=50) -> dict` — sends due rows; success ⇒ `done_at`; `FrequenteasyDown` ⇒ `attempts+1`, `next_attempt_at = now + min(2**attempts, 60) minutes`; `FrequenteasyError` on `confirm` (PIN not found, NO_PENDIENTE, YA_APLICADO with another ref, or reward id ≠ snapshot) ⇒ redemption REVIEW with `review_reason`, row done; other `FrequenteasyError` ⇒ row done with `last_error`, redemption REVIEW. `confirm` success ⇒ set `canje_id`, `aplicar`, then `consumir` if the ticket is closed, status LINKED or CONSUMED. Never raises.
- `scheduler.py`: job `loyalty_outbox` every 60 s (`IntervalTrigger`), wrapped like the other jobs, **scheduled even when `SCHEDULED_REPORTS=off`** (only the report jobs depend on that flag); does nothing when loyalty is disabled.
- Audit rows (caller commits): `LOYALTY_CONSUMED`, `LOYALTY_RELEASED` (with reason: close-unused, cancel, force-close, clean-ghosts, void-timer, manual), `LOYALTY_REVIEW` (with frequenteasy's code). Staff-close needs no hook: rewards are refused on STAFF tickets.
- Move-items and void item: no new code beyond the recalc they already do, provided `refresh_discounts` drops a target that is no longer live on this ticket (test proves it).

- [ ] **Step 1: Write failing tests** (section 4): `4.1` close with a used PRODUCT reward ⇒ CONSUMED, outbox `consume`, `process_outbox` ⇒ fake state `consumido`; `4.2` fake in fail_mode 'down' during close ⇒ close returns 200 in < 1 s, outbox row pending, `attempts` grows on `process_outbox`, after recovery ⇒ `consumido`; `4.3` close with an unused reward ⇒ RELEASED, warning text exact, fake ⇒ `pendiente`; `4.4` cancel / force-close / clean-ghosts / void-timer(close) each ⇒ release; void-timer that turns the ticket EXPRESS ⇒ nothing released; `4.5` move the rewarded beer to another ticket ⇒ source discount 0 and target ticket has no loyalty discount; void the beer ⇒ discount 0, reward LINKED waiting; `4.6` reopen a closed ticket and void the rewarded item ⇒ redemption stays CONSUMED with its discount, no outbox row; `4.7` offline apply, then `process_outbox` with fake up ⇒ LINKED + `aplicado`; offline apply with a PIN the fake does not know ⇒ REVIEW with reason; offline apply then close then recovery ⇒ CONSUMED + `consumido`; `4.8` scheduler module defines the `loyalty_outbox` job when `SCHEDULED_REPORTS=off` (import the job builder and inspect).
- [ ] **Step 2–5:** run → FAIL; implement; run module + full suite → pass; stage.

### Task 5: API endpoints

**Files:**
- Create: `backend/app/api/loyalty.py` (blueprint registered at `/api/v1/loyalty` in `backend/app/__init__.py`); `backend/tests/test_loyalty_api.py`
- Modify: `backend/app/api/tickets.py` (ticket-scoped routes; close response adds `loyalty_warnings`); `backend/tests/ci_suite.txt`

**Interfaces — Produces (all JSON; refusals are 422 `{error: code, message}` except auth 403 and disabled 409):**
- Owner (`ADMIN`): `GET /loyalty/settings` → `{enabled, base_url, api_key_set}`; `PUT /loyalty/settings` `{enabled?, base_url?, api_key?}` (empty `api_key` keeps the old one; `base_url` must start with `https://` or `http://localhost`/`http://127.0.0.1`); `POST /loyalty/test` → `{ok, rewards_count}` or `{ok:false, message}`; `GET /loyalty/rewards` → `[{reward_id, title, active, exists_in_frequenteasy, link|null}]` (refreshes `loyalty.rewards_cache` when frequenteasy answers, else uses the cache with `stale: true`); `PUT /loyalty/rewards/<reward_id>` link body; `DELETE /loyalty/rewards/<reward_id>`; `GET /loyalty/review` → REVIEW redemptions + pending outbox count; `POST /loyalty/review/<id>/resolve` `{note}` ⇒ status stays REVIEW with `resolved_at`/note in audit (owner settled it in frequenteasy).
- Manager/Admin: `POST /tickets/<id>/loyalty/lookup` `{pin}`; `POST /tickets/<id>/loyalty` `{pin}` or `{pin, reward_id, offline: true}` (offline only accepted after a lookup in the same ticket returned `FRECUENTEASY_NO_RESPONDE` within 10 minutes — store the attempt in the audit and check it); `PATCH /tickets/<id>/loyalty/<rid>` `{line_item_id}`; `DELETE /tickets/<id>/loyalty/<rid>`. Each returns the updated `ticket.to_dict()` and emits the floor update like other ticket routes.
- `GET /tickets/<id>` adds `loyalty_enabled: bool` (so the ticket screen never calls an owner route).
- POS-side PIN limit: 5 wrong PINs per user per 10 minutes ⇒ 429 `DEMASIADOS_INTENTOS` "Demasiados PIN incorrectos. Espera unos minutos.".
- The old `POST /tickets/<id>/promotions/<promotion_id>` is untouched (rewards are not `Promotion` rows).

- [ ] **Step 1: Write failing tests** (`test_loyalty_api.py`): `5.1` owner settings round trip, `api_key` never in any response body (grep every response in the test for the key string); `5.2` MANAGER on owner routes ⇒ 403; `5.3` WAITER on ticket loyalty routes ⇒ 403; `5.4` lookup ⇒ name and reward; apply ⇒ ticket dict has the redemption; `5.5` 6 wrong PINs ⇒ 429 on the 6th; `5.6` offline without a prior failed lookup ⇒ 422 `OFFLINE_NO_PERMITIDO`; with one ⇒ UNCONFIRMED; `5.7` close response carries `loyalty_warnings`; `5.8` generic settings API cannot read the key (already in Task 1) and the socket `settings:changed` is never emitted for `loyalty.*` (owner PUT goes through `/loyalty/settings`, which emits nothing with the key); `5.9` all routes ⇒ 409 `LOYALTY_DISABLED` when off, except owner settings.
- [ ] **Step 2–5:** run → FAIL; implement; run → pass; stage.

### Task 6: Frontend — Lealtad settings and review list

**Files:**
- Create: `frontend/src/components/LoyaltySettings.tsx` (card `id="lealtad"`, same look as `LicenseSettings.tsx`)
- Modify: `frontend/src/pages/manager/SettingsPage.tsx` (render after `<LicenseSettings />` inside `isAdmin`, hash `#lealtad`); `frontend/src/i18n/es.ts`, `en.ts` (`loyalty: {...}`)

**Interfaces — Consumes:** Task 5 owner routes.

- [ ] **Step 1:** Card sections: (a) on/off switch, URL field, key field (type password, placeholder "configurada ✓" when `api_key_set`, button "Cambiar"), "Probar conexión" with result line; (b) rewards table: title, "ya no existe en frequenteasy" tag, what it gives ("1 producto gratis: Cervezas nacionales", "30 min de billar", "10% de la cuenta (máx. $50)") or "sin ligar", button "Ligar"/"Editar" opening a form with kind radio (Producto / Tiempo de billar / Descuento a la cuenta) and the kind's fields (item multi-select or category select from `/menu`, pct or amount in pesos, cap, minutes); stale-cache banner "frequenteasy no respondió; se muestra la última lista"; (c) "Recompensas por revisar" list (ticket link, PIN hint, manager, amount, reason, "Marcar resuelta").
- [ ] **Step 2: Verify:** `cd frontend && npm ci && npm run build` → success; run the local stack with the fake frequenteasy (Task 8 script) and check the card renders and saves (screenshot in the task report).
- [ ] **Step 3: Stage.**

### Task 7: Frontend — Recompensa on the ticket

**Files:**
- Create: `frontend/src/components/LoyaltyRewardDialog.tsx`
- Modify: `frontend/src/pages/TicketPage.tsx` (button inside the existing `isManager` area for OPEN tickets that are not DELIVERY/STAFF, only when `GET /loyalty/settings`-derived flag `enabled` is true — expose it as `loyalty_enabled` in `GET /tickets/<id>` to avoid an owner-only call; reward lines in the totals panel :885-918; payment modal discount line :1372; close response warnings as toasts); `frontend/src/i18n/es.ts`, `en.ts`

- [ ] **Step 1:** Dialog: 6-digit numeric PIN field (inputmode numeric, autofocus) → "Buscar" → card "María López · 2ª bebida gratis" with **Aplicar** / **Cancelar**, or the refusal message; on `FRECUENTEASY_NO_RESPONDE` show "frequenteasy no responde" and a reward picker from the cached links with "Aplicar sin confirmar". Reward line on the ticket: "Recompensa: {nombre} · {recompensa}" + amount (or "Agrega el producto para aplicar la recompensa"), tag "sin confirmar" when UNCONFIRMED, "ya usada" when CONSUMED, unit picker when several eligible units, "Quitar" (manager). Live total (:566-574) includes loyalty discounts.
- [ ] **Step 2: Verify:** `npm run build` passes; on the local stack with the fake: apply, choose unit, remove, close with an unused reward (toast) — screenshots in the report.
- [ ] **Step 3: Stage.**

### Task 8: Reports, runbook, contract handout, local trial

**Files:**
- Modify: `backend/app/services/email_report_svc.py` (`_summary` :55-66 adds `loyalty_cents` = sum of `discount_cents + pool_saved_cents` of CONSUMED redemptions of the day's closed tickets; row "Recompensas de lealtad" after "Descuentos y Promociones" :299); `backend/app/api/reports.py` (`promotions_report` :138 adds a "Recompensas de lealtad" entry); `backend/tests/test_loyalty_api.py` (section 8)
- Create: `docs/DEPLOY-LOYALTY.md` (owner runbook, English); `docs/frequenteasy-api-contract.md` (Spanish, the spec's contract section expanded with request/response examples, for CJ to send); `scripts/dev/fake-frequenteasy.sh` (runs `backend/app/dev/fake_frequenteasy.py` on `127.0.0.1:8099` with demo rewards and PINs printed)

- [ ] **Step 1: Write failing tests** `8.1` email summary includes the loyalty amount for a closed ticket with a CONSUMED reward; `8.2` promotions report lists it; `8.3` both exclude RELEASED and REVIEW-without-close.
- [ ] **Step 2–4:** run → FAIL; implement; full backend suite + `npm run build` → pass.
- [ ] **Step 5:** Runbook covers: enabling, URL and key, linking rewards, the PIN flow, the outage flow and the review list, what Girish would need (a PIN field calling `POST /tickets/<id>/loyalty`), and that the bar's `.env`/compose needs no change (scheduler already runs). Stage everything.
