# Servir sin (serve a dish without an ingredient that ran out) — design

Status: draft for CJ's review, 2026-12-07.
One release. (First drafted as two; the review showed the menu warning is needed for the question to be
reachable at all, so both parts ship together.)

## Why

At Bola 8 the hot dogs ran out of onion and tomato. A hot dog is fine without them, and customers
accept that when asked. But the POS refused the whole hot dog: today, if **any** recipe ingredient
is short, adding the dish fails ("Sin stock" toast on the web POS, "Agotado" on the waiter app).
The sale was lost or staff had to work around the system.

## What CJ decided

- **The customer decides**, not the system. Staff tell the customer what ran out; the customer says
  whether to serve the food without it. So the POS must **ask the person taking the order**, never
  drop an ingredient silently.
- **Whether an ingredient can be left out belongs to the dish's recipe line**, not to the ingredient.
  Tomato can be left off a hot dog; it may be required in another dish.
- **Both parts**: the question when the dish is added and a warning on the menu before the customer
  orders. They ship together (see "The menu's sold-out list").

## Goals

1. The owner (or a manager, same as recipe editing today) marks a recipe line **"Se puede quitar"**.
2. When a dish is added and **every** short ingredient is one that can be left out, the POS shows:
   "Se acabó: Cebolla, Tomate. Pregunta al cliente." with **Servir sin ellas** and **Cancelar**.
3. **Servir sin ellas** adds the dish:
   - the left-out ingredients are **not deducted** from stock (no movement, no sale-cost row);
   - the line note gets "sin cebolla, sin tomate" (plus any note the waiter typed), so it shows on the
     kitchen screen and the printed kitchen ticket, which already show line notes;
   - the line records which ingredients were left out (for later reports and for quantity changes);
   - the price does **not** change (CJ's default; a hot dog without onion costs the same).
4. If a **required** ingredient is short, the dish stays blocked exactly as today.
5. The web POS menu shows a dish whose only short ingredients can be left out as **tappable**, with
   **"Hoy sin: cebolla, tomate"** under it, so the waiter can tell the customer before ordering. A dish
   with a short required ingredient stays greyed **Agotado**, as today. Tapping still asks (goal 2).

## Non-goals

- **"Forgot to replenish"** (fix the stock count from the order screen). Not the problem that happened,
  and it conflicts with blind counts and restock-by-case / Porcionar. Stock is corrected the usual way.
- **"Skip for this order" when the ingredient is in stock** (customer just doesn't want onion). Stays as
  today: type it in the note; stock is still deducted, as now.
- **A manual "agotado" switch** per ingredient. "Short" means the stock count does not cover the line,
  as today.
- **Substitutions** (e.g. another cheese instead). Not asked for.
- **Ingredients that come from modifiers** (sauces, flavors). Only recipe lines can be "se puede quitar";
  a short modifier ingredient still blocks, and staff pick another flavor.
- **Price changes** for a dish served without something.
- **Changing the native waiter app** (`mobile/`). Waiters use the web POS in their phone's browser;
  the native app keeps working exactly as today.

## Anti-goals (a failure even if it "works")

- An ingredient dropped without staff confirming → the customer gets a dish they didn't agree to.
- The kitchen not told → the cook adds onion that isn't there, or waits for it.
- Stock deducted for something not served, or **not** deducted for something served → counts drift
  and blind counts show false variances.
- Any way to skip deducting a **required** ingredient, or an optional one that is actually in stock.
  "Leave it out" must only work for an ingredient that is short at that moment.
- The waiter app breaking. It must keep working unchanged.

## Constraints

- Real bar: conservative changes; ticket and stock code are high-risk areas (CLAUDE.md), called out in the PR.
- Schema only through a new migration (066), guarded on 065, listed in `manifest.txt`; mirror any
  init-db schema in `app/__init__.py` (init-db runs every start).
- Every behaviour change ships with a plain-script test in `ci_suite.txt`, passing on a fresh database.
- UI text in both `es.ts` and `en.ts`; Spanish first.
- Public repo: no business numbers in this document or in tests.
- The waiter app sends the same `POST /tickets/<id>/items` and reads `422 OUT_OF_STOCK` as "Agotado";
  that answer must stay compatible.

## Approaches considered

1. **Ask when the dish is added; the server keeps the decision** — *picked.* The server
   refuses as today but says which short ingredients can be left out; the client asks and resends with
   "leave these out". The server re-checks, so the stock and the kitchen note are always right, and any
   client (web now, waiter app later) gets the same rule.
2. **Warn on the menu before ordering** — *picked, together with 1.* The menu already gets a
   sold-out list (`GET /inventory/stock-check`) that greys any dish with a short ingredient, so without
   this part the question in 1 could never be reached.
3. **Drop optional short ingredients automatically** — *rejected:* the customer must agree first.
4. **Do it with modifiers** ("Sin cebolla" options) — *rejected:* modifiers add stock, they can't
   remove a recipe line, and the owner would have to build options for every dish.

## How it works (decided)

### Data (migration 066)
- `insumos_base.can_omit BOOLEAN NOT NULL DEFAULT false` — "Se puede quitar" on the recipe line.
- `ticket_line_items.omitted_items JSONB NULL` — list of `{inventory_item_id, name}` left out of that
  line. NULL / empty = nothing left out. Written once, when the line is added.
- No data change: every existing recipe line starts as "no se puede quitar", so behaviour is unchanged
  until the owner ticks a box.

### Adding a dish (`POST /tickets/<id>/items`)
- New optional request field `serve_without: [inventory_item_id, ...]`.
- Stock check as today, except ingredients in `serve_without` are not counted.
- If something is short:
  - If **every** short ingredient is a recipe line of this dish with `can_omit = true` (and none is in
    `serve_without` already), answer **422 `OUT_OF_STOCK`** as today, plus
    `can_serve_without: [{inventory_item_id, name}]` (all the short, optional ones).
  - Otherwise answer 422 `OUT_OF_STOCK` as today, with no `can_serve_without` (blocked).
- `serve_without` is honoured only if each id is a `can_omit` recipe line of this dish **and is still
  short** for this line. If any listed ingredient is no longer short (someone restocked in between), or is
  not optional, answer **409 `SERVE_WITHOUT_STALE`** with a message; nothing is added; the client asks
  again from a fresh attempt.
- On success: the line stores `omitted_items`; its note becomes `"sin cebolla, sin tomate"` followed by
  the waiter's note, if any (names lower-cased, joined with ", "); the audit `ITEM_ADD` row carries the
  line as today (so `omitted_items` is in it).

### When stock covers only part of a line
- "Short" is judged for the whole line, as today: 2 hot dogs need 2 portions of onion. If only 1 portion
  is left, onion is short for the line, and **Servir sin ellas** leaves it out of both. The dialog says
  "No alcanza: Cebolla" (not "Se acabó") when some stock is left. Staff who want 1 with onion add two
  lines of 1. (Claude's call: keeps `omitted_items` a simple list; stock stays exact because nothing
  is deducted for what is not served.)

### Stock at sale time
- `consume_for_line_item` skips recipe lines whose `inventory_item_id` is in the line's `omitted_items`.
  It is the single place all three callers go through (add, quantity increase, send order), so a later
  quantity increase on that line leaves the same ingredients out, matching the kitchen note.
- Moving part of a line to another ticket (`ticket_ops_svc.py`, new line built from the old) must copy
  `omitted_items` along with `notes`; moving a whole line keeps it automatically.
- Voids and quantity decreases need no change: they return stock from the sale-cost rows, and left-out
  ingredients have none.

### Web POS
- Recipe editor (Menu management → dish → ingredients): a **"Se puede quitar"** checkbox per line,
  saved through the existing `POST /inventory/insumos-base` upsert (new field `can_omit`). That
  endpoint is also called from the Inventory page without the field: **a save that omits `can_omit`
  must keep the current value** (default false only on create).
- Add-item flow (`AddItemModal`): on 422 with `can_serve_without`, show the question dialog instead of
  the "Sin stock" toast. **Servir sin ellas** resends the same request (same idempotency key) with
  `serve_without`. **Cancelar** adds nothing. On 409 `SERVE_WITHOUT_STALE`, retry the plain add once
  (it will now succeed or ask again).
- The ticket line shows its note as today, so "sin cebolla, sin tomate" is visible on the order.

### The menu's sold-out list (`GET /inventory/stock-check`)
- Today both apps read `blocked_items` (and `remaining_by_item`) from this endpoint and grey any dish with
  a short recipe line, so the dish can't be tapped.
- **`blocked_items` and `remaining_by_item` stay exactly as they are**, so the waiter app keeps behaving as
  today (greyed "Agotado").
- New field **`serve_without: {menu_item_id: [ingredient name, ...]}`**: dishes in `blocked_items` whose
  short recipe lines (quantity 1) are **all** `can_omit`. The web POS treats a dish listed here as
  tappable and shows "Hoy sin: …" under it, instead of greying it.
- Same simple rule the endpoint uses today (stock vs. recipe quantity, no auto-conversion). The add-time
  check stays the authority; if they disagree, adding asks or refuses as described above.

### Waiter app (`mobile/`)
Out of scope (CJ, 2026-12-07): waiters use the web POS in their phone's browser. The native waiter app is
not changed and keeps behaving exactly as today (`blocked_items` is unchanged). The new
`serve_without` field and `can_serve_without` answer are available if Girish wants them later.

## Tests (plain script `test_serve_without.py`)
Own test dish and ingredients; covers: optional short → 422 with `can_serve_without`; required short →
422 without it; resend with `serve_without` → 201, note "sin …", `omitted_items` set, no movement or
sale-cost row for the left-out ingredient, the rest deducted; `serve_without` for an in-stock or
non-optional ingredient → 409 and nothing added; quantity increase on that line skips the same
ingredient; void returns only what was deducted; `can_omit` saved and returned by the recipe endpoint;
a dish with no optional lines behaves exactly as before; a save without `can_omit` keeps it; a partial
move keeps `omitted_items`; `stock-check` keeps the dish in `blocked_items` and lists it in
`serve_without` only when every short line is optional; 2 hot dogs with onion for 1 → asked, both
without onion, no onion deducted.

## Left to the builder
- Exact dialog layout and wording beyond the strings above (keep es/en).
- The dialog and the "Hoy sin" line must work on a phone screen (waiters use the web POS there).
- Where in the recipe editor row the checkbox sits.
- Whether to also make `stock-check` cheaper (it runs a query per dish today); not required.
- Whether `omitted_items` also shows in the owner's reports — not required now; the data is kept so
  a later report can count "how often we ran out".
