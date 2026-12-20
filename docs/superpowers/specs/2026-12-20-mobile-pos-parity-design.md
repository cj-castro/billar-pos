# Mobile app parity with the POS: same rules on the phone

Status: draft for CJ's review, 2026-12-20. Mobile only (`mobile/`); no backend behaviour change.
Six parts. Each ships as its own pull request (Part 2 as three, 2a / 2b / 2c), in the order in
"Build order". Parts 1, 2, 3, 4, 5 and 6b touch high-risk areas (stock reversal, cash close, ticket open and
items, payments, receipts) and 6d edits CI, so each of those PRs calls it out for human review
(see `CLAUDE.md`).

## Why

The Expo staff app was last aligned with the backend on 2026-11-07. Since then the web POS and
the backend gained rules the phone does not follow, so the same job gives a different result
depending on the device:

- A void from a phone books the product as waste, always, and stores the reason `mobile`.
- A manager closing the register from a phone pays every pending tip as if the drawer covered
  it, cannot record cash put into the drawer, and (with the count switch off) sees a made-up
  "surplus" because the blind count is not respected.
- A pool table freed by "cuenta solicitada" still shows "bill requested" on the phone and
  sends taps to the old bill.
- A dish that can be served without an ingredient shows "Agotado" on the phone.
- With no printer the phone says "impreso" and shows nothing.

An audit of `mobile/` against `frontend/src` and `backend/app` found these gaps. A separate small
PR (`fix/mobile-sync-quick-fixes`) already removes the dead earnings card, fixes the license error
messages, owner-only payment-edit handling, the STAFF ticket type, the print message and the
version number. This spec covers everything else.

## Goals

1. A phone follows the same stock, money and table rules as the POS, by calling the same
   endpoints the web calls.
2. Every question the web asks the staff member before a risky action, the phone asks too.
3. Each part can be built, tested and merged on its own; none needs a backend change.

## Non-goals

- Any backend behaviour change. If a part cannot work without one, it is in "Open points for CJ".
- Entering the frequenteasy PIN on the phone (the loyalty spec says web-only).
- Menu management, fixed costs, portion control (Porcionar), inventory delete/replace, the
  license page, loyalty settings.
- Opening Rappi / Uber Eats orders from the phone (see 6b).
- Comps ("Cortesía") on the phone (see "Open points for CJ").
- Printing slips from the phone (envelope, tip distribution, corte). The close keeps telling the
  manager to print them from the POS.

## Constraints

- No backend change. The phone calls existing endpoints. Where a field is new to the phone but
  old to the server (`serve_without`, `cash_entries`, `loyalty_redemptions`), a server that lacks
  it must give today's phone behaviour, never a crash (`?? {}`, `?? []`, a 404 hides the button).
- Strings in both languages in `mobile/src/i18n/mobile.ts` (`mobileEs` and `mobileEn`; the type
  enforces parity). Spanish is primary.
- Money is integer cents. The phone never computes a total, tax or expected cash; it only
  computes the pieces for the tips (2b), as the web does, and the server re-checks them.
- Tests in the existing style: Jest unit tests (`npm test`, files under `__tests__/`, pure logic
  in `*Model.ts`), and contract tests under `mobile/src/features/*/__contract__/` that run
  against a real backend (`npm run test:contract`, docker `billarmobile`; not in CI). Contract
  tests need a backend at migration 066 or later and an open register.
- Checks before every PR: `cd mobile && npm ci && npx tsc --noEmit && npm test -- --ci`
  (`CLAUDE.md`), plus `npm run lint`. Contract tests are run by the builder by hand and the PR
  says so.
- High-risk areas (Parts 1, 2, 3, 4, 5, 6b, and the CI edit in 6d): the PR description names them. No existing test is
  weakened to make a change pass.
- The public-repo rule applies to tests and fixtures: round example numbers only.
- Conflict to avoid: `fix/mobile-sync-quick-fixes` changes the print message, the STAFF ticket
  type and the payment-edit handling, so it likely touches `TicketExtras.tsx`, `PayScreen.tsx`
  and `ManagerActions.tsx`. Build Parts 1 and 5 after it merges, or rebase on it.

## Approaches considered

| Part | Chosen | Not chosen, and why |
|---|---|---|
| 1 | The phone asks the same question as the web ("¿Qué pasó con el producto?"), only when the server would reverse stock, sends `disposition`, and asks a real reason. | Default to `RETURNED` silently: wrong the other way (invents stock for a beer that was poured). Keep the server default `WASTED` silently: today's bug, every void is a loss. |
| 2 | Full parity with the web close on the phone: same steps, `tips_paid_cents`, pending tips, cash entry, true blind count. | (a) Block cash close on phones with "ciérralo desde el POS": safe and small, but the owner wants the phone to do everything. Kept as the fallback if CJ prefers it; it is a few lines (hide the close button when `/cash/status` says count mode, show a message). (b) Change the backend default so a close without `tips_paid_cents` pays only what the drawer holds: not our call, and it changes web behaviour. |
| 3 | The resource's own status wins on the phone (AVAILABLE = free, opens a new ticket). | Make the phone ask the server who holds each table on every refresh: more requests for a case the status already tells. Used only for the one ambiguous case (3, step 4). |
| 4 | Same dialog and rules as the web, asked when the line is sent (the phone's "add"). | Ask when the dish is tapped: the phone drafts offline and the stock answer only exists when the server is asked, so the question belongs at send. |
| 5 | A receipt sheet using `GET /tickets/:id/receipt-preview`. | Draw the receipt from ticket fields on the phone: it would drift from the printer layout; the server already has the layout and a test that keeps it in step with the print agent. |
| 6d | A copy script plus a test that fails when the copy differs. | Import the web file directly from `mobile/`: Metro cannot import outside the project root (same reason `scripts/sync-tokens.mjs` copies the design tokens). |

## Build order

1 (void / quantity disposition), 2a (blind-count display), 3 (pool table), 2b (tips paid +
pending tips at close), 4 (servir sin), 2c (cash entry), 5 (receipt on screen), 6 (small items).

Reasoning: stock and money errors that happen today on every use first (1, 2a), then the case
that loses a group of customers or puts orders on the wrong bill (3), then the close that moves
real money (2b, after the display fix it builds on), then lost sales (4), then conveniences (2c,
5, 6).

---

## Part 1: Void and quantity decrease ask what happened to the product

### Today on the phone

- `voidItem(ticketId, itemId, pin, reason)` (`mobile/src/api/endpoints/tickets.ts`) sends
  `{pin, reason}`. `TicketExtras.tsx:197` passes the literal reason `'mobile'`. No `disposition`.
- `updateQty(ticketId, itemId, quantity, pin)` sends `{quantity, pin}`. No `disposition`.
- The ticket discount sheet (`TicketExtras.tsx:263`) sends the literal reason `'mobile'`
  (`setDiscount` in `ticketOps.ts` already takes `reason`; the literal lives in the screen).

### Why it is wrong

The backend (`backend/app/api/tickets.py`, `void_item` and `update_item_quantity`) reads
`disposition` (`RETURNED` or `WASTED`) and, when missing, uses `WASTED`
(`inventory_svc.reverse_for_line_item`: `RETURNED` puts the stock back, `WASTED` undoes the sale
and writes the same quantity off as waste at its cost). So every void from a phone becomes a
waste record, and a sealed beer taken back looks like a loss in the reports. The reason `mobile`
tells the owner nothing; the web forces a real one (`void_item` refuses an empty reason or the
word `void`; `set_discount` refuses an empty reason when the percentage is above 0).

### Target behaviour

The web rules (`TicketPage.tsx`, `confirmVoid`, `DispositionChoice`, `ReasonDialog`):

**Void a line** (line menu, "Anular"):
1. If the line's `status` is not `STAGED`, show "¿Qué pasó con el producto?" with two options:
   "Se tiró" ("Ya servido, preparado o abierto") and "Regresó al inventario" ("Sin abrir, se
   puede vender"). The default is "Se tiró" (the server default, so a staff member who just
   taps through never invents stock). For a `STAGED` line (never sent, nothing left stock) skip
   the question and send no `disposition`. A line created on the phone is always `SENT`, so
   phone-created lines always ask; `STAGED` lines come from tickets built on the web.
2. Ask the reason: a list, same words as the web (`VOID_REASONS`): "Error de captura", "Cliente
   cambió de opinión", "Producto con problema", "Prueba", "Otro". "Otro" needs at least 3
   characters typed. An optional detail field for the other reasons. Reason sent: `Otro: <text>`;
   or `<reason>: <detail>` when a detail was typed; or `<reason>`. A short hint under the list:
   "¿Se regaló al cliente? Cancela y usa Cortesía en la web." (the phone has no comp; see Open
   points).
3. Manager PIN (the existing PIN pad). The order is disposition, reason, PIN, so a wrong PIN
   keeps the answers.
4. Send `DELETE /api/v1/tickets/:id/items/:itemId` with `{pin, reason, disposition}`
   (`disposition` omitted for `STAGED`).

**Lower a quantity** (qty sheet, new quantity below the current one):
1. If the line is not `STAGED`, ask the same disposition question ("Quitar 1 × <name>" style
   title). No reason is asked: the endpoint takes none.
2. Manager PIN.
3. Send `PATCH /api/v1/tickets/:id/items/:itemId` with `{quantity, pin, disposition}`.
   Raising a quantity sends `{quantity}` only, as today.

**Ticket discount** (manager, "Descuento"):
1. After picking a percentage above 0, ask the reason from `DISCOUNT_REASONS`: "Cliente
   frecuente", "Compensación por servicio", "Promoción del dueño", "Convenio", "Otro" (same
   `Otro: <text>` rule). Removing the discount (0%) asks nothing and sends no reason.
2. Send `PATCH /api/v1/tickets/:id/discount` with `{pct, reason}`.

The reason lists are constants in one new file (`features/waiter/ticket/reasons.ts`), copied
word for word from `TicketPage.tsx` so the owner's reports group phone and web reasons together.
They are not translated (the server stores the Spanish text, as the web does).

### Errors

`401 INVALID_PIN` (existing PIN-pad handling and cooldown stay), `403 MANAGER_REQUIRED`,
`403 TICKET_CLOSED`, `409 ALREADY_VOIDED` (say "Este artículo ya fue anulado" and refresh),
`409 ITEM_COMPED` and `409 ITEM_VOIDED` (quantity), `422 REASON_REQUIRED`, `422
INVALID_DISPOSITION`, `422 INVALID_QUANTITY`. The reason and disposition screens make
`REASON_REQUIRED` and `INVALID_DISPOSITION` unreachable; if the server still answers them, show
its message.

### Tests

Jest: a pure `voidPlan(line)` / `reasonText(pick, detail)` in a model file: `STAGED` skips the
question, `SENT` / `IN_PROGRESS` / `READY` / `SERVED` ask; "Otro" with 2 characters is refused,
with 3 is `Otro: abc`; `<reason>: <detail>` and bare `<reason>`. `TicketExtras.test.tsx`: the
void flow shows the question for a `SENT` line and not for a `STAGED` one; the request carries
`disposition` and a real reason, never `mobile`; the quantity flow asks the question only on a
decrease; the discount at 0% asks no reason and sends none. The existing void / quantity tests
that expect `reason: 'mobile'` are updated to the new flow (the behaviour changed on purpose);
none is weakened.
Contract (`waiter.contract.test.ts` or a new `stock.contract.test.ts`; use a seeded dish that has
recipe lines, and read stock through `GET /inventory` (`stock_quantity` per item) and
`GET /inventory/:id/movements` as `manager`): void a sent line with
`RETURNED` and read the ingredient's stock before and after (back to the start); void with
`WASTED` (stock stays down, the line's sale cost row is gone, a waste movement exists); void
without `disposition` equals `WASTED`; quantity 3 to 2 with `RETURNED` restores one unit's
worth; a void with reason `void` is `422 REASON_REQUIRED`.

---

## Part 2: Cash close parity (high-risk: cash sessions)

### Today on the phone

`mobile/src/features/manager/cash/CashScreen.tsx`, `api/endpoints/cash.ts`, `cashModel.ts`.

- Count mode (setting `cash.count_by_denomination` on, reported by `GET /cash/status` as
  `count_by_denomination` with a `denominations` table): the sheet is a reminder, the count
  grid, then "what stays" (`closeStep`: `reminder`, `count`, `left`), then a note. The request is
  `{count, drawer_left, notes}` (`closeCash`). It never sends `tips_paid_cents`.
- The reminder says "Paga las propinas ... antes de contar". The web says the opposite
  ("NO pagues propinas todavía: el POS te dice cuánto sacar"): the web counts the whole drawer
  first and the POS takes the tips out of the count.
- Non-count mode: the sheet shows `Esperado` from `sum.expected_cash_cents ?? 0`, then the
  difference.
- The cash card shows no pending tips, and there is no way to record cash put into the drawer.

### Why it is wrong

1. **Pending tips are paid as if the drawer could cover them.** `close_session`
   (`backend/app/api/cash_session.py`) only treats a close as having unpaid tips when the body
   has `tips_paid_cents` (count mode on). Without it, `tip_debt_svc.record_close(..., paid=None)`
   sets paid = due, and due is tonight's tips plus the pending balance carried from earlier
   nights. On a night the drawer cannot cover the tips, a phone close writes "all paid" while the
   staff were paid less: the debt disappears from the books and expected cash is wrong.
2. **No "what stays" suggestion and a wrong note rule.** The web suggests what stays (the fund,
   or everything when the drawer holds less than the fund) and asks for a note only when what
   stays differs from `min(fund, counted after tips)`; the server enforces that rule
   (`should_stay = min(target, counted total)` in `close_session`). The phone compares against
   the fund alone (`canCloseCounted` in `cashModel.ts`), so it demands a note the server does not
   require whenever tips leave less than the fund in the drawer.
3. **The blind count is not respected in non-count mode.** `_strip_for_viewer` removes
   `expected_cash_cents`, `cash_over_short_cents` and the projected tips from a manager's
   summary while the session is OPEN (`conteo_ciego: true`; sales fields are owner-only always,
   `ventas_ocultas: true`). The phone reads the missing field as 0, so the sheet shows
   "Esperado $0.00" and the entire count as a surplus ("sobrante") before the close is sent.
4. **No cash entry.** `POST /cash/current/entries` exists (migration 061); the phone cannot use
   it, so cash put in from the safe shows as an unexplained difference.

### What does not change

Count mode only: with the switch off the server ignores `tips_paid_cents` and pays all tips
(`has_count and required and 'tips_paid_cents' in data`), so the legacy close keeps its body and
gets only 2a. Opening the register is not changed. The close still needs no open tickets
(`409 OPEN_TICKETS`).

### 2a: true blind count in non-count mode (and no fake sales)

Target:
- The summary type gains `conteo_ciego?: boolean` and `ventas_ocultas?: boolean`
  (`CashSummary` in `cash.ts`; both come in the summary object of
  `GET /cash/current/summary`).
- Non-count close sheet: show the expected cash and the difference **only when
  `conteo_ciego === false`** (the owner). A manager sees neither; the counted field stays, and
  the sheet says "El esperado se muestra al cerrar" (a new string). After `POST /cash/close`
  the response summary has `expected_cash_cents` and `cash_over_short_cents` for the closing
  manager (the session is CLOSED by then, so the server stops hiding them); the existing
  closed-summary card shows them as today.
- Cash card: hide the "ventas efectivo / tarjeta" lines and the closed card's "ventas" line when
  `ventas_ocultas === true` (a manager never receives them; today they render "—").
- Same field is read elsewhere: the overview tiles (`overviewModel.ts`, `money()`) read
  `total_sales_cents`, `cash_sales_cents` and `card_sales_cents` with no guard, so for a manager
  they are `undefined`, not 0; hide those tiles when `ventas_ocultas`. The cash card's
  `line-expected` (`CashScreen.tsx`, non-count mode) formats `expected_cash_cents` unguarded;
  hide it when the field is absent.
- A summary without `conteo_ciego` (older server) is treated as blind (hide, never show 0).
- Count mode already shows no expected cash before the close, for managers and owner alike.
  That stays (Calls made).

Tests: Jest on `CashScreen.test.tsx` and `cashModel.test.ts`: a manager summary without
`expected_cash_cents` shows no "Esperado" line and no difference while typing; an owner summary
with `conteo_ciego: false` shows both; sales lines hidden when `ventas_ocultas`. Contract
(`manager.contract.test.ts` or new `cash.contract.test.ts`): `GET /cash/current/summary` as
`manager` has `conteo_ciego: true` and no `expected_cash_cents` key; as `admin` it has the key.

### 2b: tips paid and pending tips at close

The close in count mode becomes the web's, step for step. Steps in the sheet (Spanish UI):

1. **Reminder.** "Registra todos los gastos antes de contar. NO pagues propinas todavía: la
   app te dice cuánto sacar." (replaces today's text, both languages.)
2. **Contar caja.** The count grid, for the **whole drawer before paying tips** ("Cuenta TODO lo
   que hay en la caja, antes de pagar propinas").
3. **Propinas (se pagan de la caja)**, new step, read-only, computed from the count:
   - "A pagar: <tip_payout_cents>" with the split "piso / barra / cocina" from
     `tip_distribution` (`floor_cents`, `bar_cents`, `kitchen_cents`: open register = tonight's
     share plus its pending).
   - If `tips_pending_in_cents > 0`: "Incluye propinas pendientes de noches anteriores:
     <amount>".
   - "Saca de la caja:" the pieces to take out ("3 × $500 · 1 × $100"), the "Después de
     propinas quedan <amount>" total.
   - The same three notices as the web, from the same conditions (see the rules below):
     tips not covered, no exact change, centavos stay in the drawer. Strings are the web's
     `cash.count.tipsNotCovered`, `tipsNoChange`, `tipsCentavos`, `tipsTakeOut`,
     `afterTips`, `tipsPendingIn`, `noTips` in `frontend/src/i18n/es.ts`, copied into
     `mobile.ts`.
4. **¿Qué se queda en caja?** The existing grid, now capped per row by what is left after tips,
   pre-filled with the suggestion (`suggestLeft`), a "Volver a la sugerencia" link once the
   manager edits it, and the faltan / sobran line measured against `shouldStay`, not the fund.
   The note is required exactly when what stays is not `shouldStay`.
5. **Va al sobre.** Read-only: after-tips count minus what stays.
6. **Confirm** (a `ConfirmDialog`): "Después de propinas / Se queda en caja / Va al sobre",
   then submit.

Rules ported to `cashModel.ts` from `frontend/src/utils/cashCount.ts` (same names, same
behaviour; this is the part that must not drift): `shouldStayCents(countedTotal, fundTarget)` =
`min(fundTarget, countedTotal)`; `pickPieces(counted, denoms, target, 'most' | 'fewest')`
(bounded knapsack, "fewest" pieces for tips, "most" for what stays); `suggestLeft`;
`payTips(counted, denoms, tipCents)` returning `{tipLines, paid, after}` (when the whole count
is at or below the tips, take everything). Derived flags, as in `CashSessionPage.tsx`:
`smallestCoin` = smallest `cents` in `denominations`; `tipsUnpaid = tipPayout - paid`;
`tipsNotCovered = tipPayout - fullTotal >= smallestCoin`;
`tipsNoChange = !tipsNotCovered && tipsUnpaid >= smallestCoin`;
`tipsCentavos = 0 < tipsUnpaid < smallestCoin`. `canCloseCounted` uses `shouldStay`.

Request (count mode):
`POST /api/v1/cash/close` `{count: <pieces after tips>, tips_paid_cents: <paid>, drawer_left:
<what stays>, notes}`. `count` is the drawer **after** paying tips (this is what the server
stores as the close count), not what the manager typed.

Before sending, as the web does: refetch `GET /cash/current/summary`; if `tip_payout_cents`
differs from the value the screen used, do not send, say "Las propinas cambiaron (ahora
<amount>). Revisa el conteo y vuelve a cerrar." and go back to step 2. If the typed count is 0
and tips are due, ask first: "No contaste efectivo y hay propinas por pagar" with "Volver a
contar" and "Sí, la caja está vacía" (web `zeroWithTips*` strings). A zero count with no tips
due keeps today's zero-count confirm.

Server answers to handle (all `422`, all with a Spanish `message`):

| code | when | phone does |
|---|---|---|
| `TIPS_CHANGED` (`field: tips_paid_cents`) | `tips_paid_cents` is more than due: tips changed while closing | Show "Las propinas cambiaron...", refetch the summary, back to step 2. |
| `TIPS_UNPAID_WITH_CASH` | tips left unpaid while a bill or coin in the after-tips count could pay part of them | Show the server message, back to step 2. Should not happen if the port is faithful; it is the safety net. |
| `VALIDATION` (`field: tips_paid_cents`) | not a whole non-negative number | Show the message. |
| `NOTE_REQUIRED`, `COUNT_REQUIRED`, count errors (`field`, `key`) | as today | Existing handling. |
| `409 OPEN_TICKETS`, `404 NO_OPEN_SESSION` | as today | Existing handling. |

After the close, the closed-summary card also shows tips paid and what stays pending
(`tips_paid_cents`, `tips_pending_after_cents` from the response summary) when above 0, and the
existing envelope card. The print hint says the tip slip and the envelope slips are printed from
the POS.

Pending tips on the cash card: source is `GET /cash/tip-debt` (manager or owner; `balance_cents`
and the area split). A line "Propinas pendientes: <amount>"
(`tips_pending_in_cents`, shown to managers and the owner; neither is a blind field) with the
area split from `tip_debt` (`floor_cents`, `bar_cents`, `kitchen_cents`). Paying pending tips is
**owner only** on the server (`POST /cash/tip-debt/payments` is `403 FORBIDDEN` for a manager),
so the button "Pagar propinas pendientes" appears only when the user's role is `ADMIN`: amount,
source ("De la caja de hoy" only while a register is open, or "De fuera"; the button also shows with
the register closed, as the web panel does), required note
(1 to 500 characters), a manager PIN; body `{amount_cents, note, pin, source: 'DRAWER' |
'OUTSIDE'}`. Errors: `401 INVALID_PIN`, `422 VALIDATION` (`field` `amount_cents`, `note` or
`source`; amount must be between 1 cent and the balance), `422 NO_OPEN_SESSION` (source
`DRAWER` with no register). A manager sees the balance and a line "Solo el dueño puede pagarlas".

Tests: Jest in `cashModel.test.ts`: `payTips` with fixtures that cover every flag (drawer covers
the tips; drawer smaller than the tips: takes everything and `tipsNotCovered`; drawer larger
but every piece left bigger than what is owed: `tipsNoChange`; a few centavos below the
smallest coin: `tipsCentavos`, no debt), `pickPieces` ties (coins stay for the fund, big bills
go to tips), `suggestLeft` when the count is below the fund (leaves everything),
`canCloseCounted` with `shouldStay` (no note when the drawer holds less than the fund and
everything stays). `CashScreen.test.tsx`: the six steps in order; the request body has
`tips_paid_cents` and the after-tips `count`; tips changed between steps blocks the send; the
zero-with-tips dialog; the three server errors; the owner-only pay button.
Contract (new `manager/__contract__/cash.contract.test.ts`, which sets `cash.count_by_denomination` on as
`admin` via `PUT /settings/cash.count_by_denomination` with body `{value: 'on'}` ('off' to
restore; the server can refuse 'on', see `OwnerLimits.tsx`), needs no open tickets (`POST
/cash/close` is `409 OPEN_TICKETS` otherwise: force-close leftovers first or run it alone), closes and reopens the register itself, and leaves
the flag and an open register as it found them so the other suites keep working; it closes a
ticket paid by card with a tip first so tips are due, and asserts differences, because the pending
tips ledger is shared and survives between runs): a close with
`tips_paid_cents` below due stores `tips_pending_after_cents` and the next opening's summary has
the same `tips_pending_in_cents`; `tips_paid_cents` above due is `422 TIPS_CHANGED`; unpaid tips
while the after-tips count holds a bill smaller than the unpaid amount is `422
TIPS_UNPAID_WITH_CASH`; a manager's `POST /cash/tip-debt/payments` is `403`, the admin's is
`201` and lowers `GET /cash/tip-debt` `balance_cents`.

### 2c: cash entry ("Entrada de efectivo")

Target: on the open register's cash card, next to "Gastos", a button "Entrada de efectivo".
Sheet: amount (pesos with centavos, as the expense sheet), source chips "Caja fuerte" /
"Dueño" / "Otro" (`SAFE`, `OWNER`, `OTHER`), a required note ("ej. Reponer fondo", 1 to 500
characters), a manager PIN. Help text, as the web: "Efectivo que entra a la caja: reponer el
fondo o cubrir propinas. Al abrir: primero cuenta y abre la caja, luego mete el efectivo y
regístralo aquí." Request: `POST /api/v1/cash/current/entries` `{amount_cents, source, note,
pin}`. The card lists the session's entries ("Entradas de esta caja": source, note, time,
amount) from `summary.cash_entries`, and shows `cash_in_cents`. A manager sees their own
entries during the blind count (the server does not hide them). The phone never deletes an
entry (owner-only on the server; the owner deletes from the web). The same client-side cooldown
rule as the ticket PIN pad (3 wrong PINs, 30 seconds) applies.

Errors: `422 VALIDATION` with `field` `amount_cents` (also "El monto es demasiado grande."
above the maximum), `source` or `note`, with the server's Spanish message; `401 INVALID_PIN`;
`404 NO_OPEN_SESSION`; `403 FORBIDDEN` for a waiter (the screen is manager-only anyway).

Tests: Jest: the form validates amount > 0 and a non-blank note before asking for the PIN; body
shape; the list renders from `cash_entries`. Contract: an entry raises `cash_in_cents` in the
summary, a wrong PIN is `401` and writes nothing, a bad source is `422`, as `waiter` it is
`403`.

---

## Part 3: A pool table freed by "cuenta solicitada" is free on the phone (high-risk: ticket open)

### Today on the phone

`floorState.ts`, `deriveCard`: any ticket in `GET /tickets/pending-payment` that references the
resource wins over the resource's status, so a freed pool table shows `BILL_REQUESTED`, and a tap
opens the old bill (`FloorScreen.tsx`, `onCard`).

### Why it is wrong

`POST /tickets/:id/request-payment` on a pool table stops the timer and sets the table
`AVAILABLE`; the ticket stays OPEN with `payment_requested` and keeps its `resource_id`.
Migration 065 lets a new ticket open on that table; `table_svc.holder` (the OPEN ticket whose bill
is not requested) is the table's real occupant. The web floor (`ResourceCard.tsx`) simply follows
`resource.status`: `AVAILABLE` opens a new ticket, `IN_USE` opens `active_ticket_id`. The phone
cannot seat a new group, and once the web has seated one, taps and orders can go to the old bill.

### Target behaviour

In `deriveCard`, the resource's own status decides, like the web:
1. `INACTIVE` stays inactive.
2. `status === 'AVAILABLE'`: state `FREE`, `ticketId` null, even if a pending ticket references
   the table. The tap opens the "abrir mesa" screen (`POST /tickets`), which already maps `409
   RESOURCE_OCCUPIED`.
3. `status === 'IN_USE'`: the card's ticket is `active_ticket_id`. If that ticket is not in the
   pending list, state `OCCUPIED` (as today).
4. If it **is** in the pending list: for a regular table or bar seat, keep `BILL_REQUESTED` (the
   bill was requested and the table is still theirs). For a **pool table** this can hide a
   second ticket, because `active_ticket_id` is the newest OPEN ticket of the resource,
   including one whose bill was requested (`resources.py`), while the real holder is the newest
   OPEN ticket **without** a requested bill (`table_svc.holder`). So for pool tables only, ask
   `GET /tickets?status=OPEN&resource_id=<id>` and take the newest ticket with
   `payment_requested` false: if there is one, the card is `OCCUPIED` and opens that ticket;
   otherwise `BILL_REQUESTED`. (Real case: a seated group's older tab is moved onto a pool
   table whose previous bill is newer.) This is one extra request, only for pool cards in this
   state, and the result is cached with the floor query.
5. The old bill stays reachable from the existing pending-bills list on the floor
   (`FloorModel.pendingBills`), the manager's "Cuenta pedida" tickets filter, and the pay screen.
6. An unsent draft stays attached to its ticket id; the floor's "unsent" bar already resolves
   the table code from the pending ticket when the table moved on.

The manager floor (`features/manager/floorModel.ts`, `floorTiles`) is a separate copy of this
rule: it also lets any pending ticket on the resource win (`BILL_REQUESTED`). It gets the same
order (resource status first, then the pool-table check). The phone does not call
`clear-payment-request` today, so its `409 RESOURCE_OCCUPIED` needs no new row.

The pending list is refreshed by the existing `floor:update` realtime invalidation.

### Errors

`409 RESOURCE_OCCUPIED` on open (another group took the table between refreshes): existing
message, refresh the floor.

### Tests

Jest (`floorState.test.ts`, `FloorScreen.test.tsx`): AVAILABLE pool table with a pending ticket
on it is `FREE` and its tap opens the open-table route; IN_USE regular table with a pending
active ticket is `BILL_REQUESTED`; IN_USE pool table whose `active_ticket_id` is pending and a
non-pending OPEN ticket exists is `OCCUPIED` with that ticket (mock the list call); with none, it
is `BILL_REQUESTED`. The existing test that expects a freed pool table to show
`BILL_REQUESTED` is replaced (the behaviour changed on purpose).
Contract (`waiter.contract.test.ts`): request payment on a pool table, `deriveCard` shows
`FREE`; open a new ticket on it as `waiter` (`201`); `deriveCard` now shows `OCCUPIED` with the
new ticket id; the old ticket is still in `listPendingPayment`; cancel or force-close both
tickets at the end.

---

## Part 4: "Servir sin" (high-risk: ticket items and stock)

### Today on the phone

A dish with any short ingredient is greyed "Agotado" and cannot be added: `MenuScreen.tsx` and
`ConfiguratorScreen.tsx` use `stock.blocked_items` only; `sendOrchestrator.ts` turns any `422`
into `FAILED` with error `OUT_OF_STOCK` ("Agotado") and drops the server's `can_serve_without`.

### Why it is wrong

Since migration 066 a recipe line can be marked "Se puede quitar". The server then answers a
refused add with `422 OUT_OF_STOCK` plus `can_serve_without` (`[{inventory_item_id, name,
available}]`), and accepts a resend with `serve_without: [inventory_item_id, ...]`. The web asks
the customer through staff ("Se acabó: Cebolla, Tomate. Pregunta al cliente.") and the sale is
kept. On a phone that sale is lost. (The serve-without spec put the phone out of scope for that
release; this brings it in.)

### Rules (the server's, `serve_without_svc.py`; the phone does not decide them)

- The server offers only when every short ingredient is an optional recipe line of this dish,
  none comes from a chosen modifier, not every recipe line would be left out, and none has an
  automatic parent (loose cigarette, shot).
- On a resend, `serve_without` is honoured only for ids that are optional **and still short**.
  Otherwise `409 SERVE_WITHOUT_STALE`, nothing added.
- On success the line gets `omitted_items` and its note becomes "sin cebolla, sin tomate", plus
  the typed note after " · ". The price does not change. The omitted ingredients are not
  deducted.

### Target behaviour

**Menu and configurator.** `StockCheck` (`domain/types.ts`) gains `serve_without?:
Record<string, string[]>` (dish id to ingredient names, sorted). A dish in `blocked_items` that is
also a key of `serve_without` is **not** greyed: it is tappable and shows, instead of the price
line's "Agotado", "Hoy sin: cebolla, tomate" (names lower-cased, joined with ", ", as the web).
A dish in `blocked_items` with no `serve_without` entry stays "Agotado". The configurator's
`soldOut` follows the same rule. Modifiers in `blocked_modifiers` stay disabled.

**Sending.** The draft stays offline and local as today. The question is asked when the line is
sent (the phone's "add"), per line:
1. `sendDraft` posts lines one at a time. When a line gets `422 OUT_OF_STOCK` with a non-empty
   `can_serve_without` (the phone reads it from `ApiError.details`), that line becomes `FAILED`
   with error `OUT_OF_STOCK` and a new `serveWithoutOffer: [{inventory_item_id, name,
   available}]`. The orchestrator then **goes on with the other lines**, exactly as it does today
   for any definitive refusal (`break` out of that line's loop only). Nothing sent is undone and
   nothing unsent is lost.
2. In the draft screen that row says "Se acabó: Cebolla, Tomate" (every offered `available` is 0)
   or "No alcanza: Cebolla" (some stock left), and has a button "Servir sin ellas". Tapping it
   opens the web's dialog as a sheet: title as above, the dish name, "Pregunta al cliente.",
   buttons "Servir sin ellas" and "Cancelar" (strings `serveWithout.*` from the web, copied into
   `mobile.ts`). Cancel leaves the line as it is (the waiter can remove it or change it).
3. "Servir sin ellas" stores the agreed ids on the draft line (`serveWithout: string[]`,
   `serveWithoutAgreed: string[]`), sets it back to `PENDING` and sends. The resend uses the
   **same Idempotency-Key** (the refused post created nothing) and adds `serve_without` to the
   body (`AddItemBody` / `AddItemBodyDep` gain `serve_without?: string[]`). `resetAttempt: true`
   already makes a refused line a fresh line.
4. If the resend gets `422` again with offered ids that are all already agreed, the orchestrator
   resends once more with the union and no new question (the web does the same
   (`AddItemModal.runAdd`)); it only loops when the id set grows, so it ends. If the offer has
   ids the customer has not agreed to, the line goes back to `FAILED` and asks only about the new
   ones; the resend then carries agreed plus new.
5. `409 SERVE_WITHOUT_STALE` (something was restocked): clear `serveWithout`, resend the plain
   line once with the same key, keeping the agreed ids in memory. If that gets a new `422` offer
   that is a subset of the agreed ids, resend silently with the offer's ids (step 4); only ids the
   customer has not agreed to are asked about. A second stale
   answer marks the line `FAILED` / `UNKNOWN` with the server message.
6. A `422 OUT_OF_STOCK` **without** `can_serve_without` is "Agotado" as today (a required
   ingredient is short): no question.
7. Success: the line leaves the draft as today; the sent confirmation shows "<dish> añadido sin
   <names>" (`serveWithout.added`) for those lines.

The new draft fields are optional, so the persisted draft (`bola8.waiter.drafts`, version 1)
needs no migration. `sendableLines` does not include a `FAILED` / `OUT_OF_STOCK` line (it waits
for the waiter's answer); the global "Enviar" never sends a refused line with no agreement.

**Ticket and kitchen.** The ticket line already shows its note, which carries "sin cebolla";
the kitchen screen (`kdsModel.ts`, `note: l.notes`) shows notes, so the kitchen sees it with no
change. `TicketLineItem` gains `omitted_items?: {inventory_item_id: string; name: string}[]`
(sent by every line, `[]` when none), typed but not displayed separately. Quantity and voids need
nothing: the server skips omitted ingredients on a quantity increase and returns only what was
deducted on a void.

### Errors

`422 OUT_OF_STOCK` (with or without the offer), `409 SERVE_WITHOUT_STALE`, `422 VALIDATION`
(`serve_without` not a list of ids: a bug if it happens, show the message), plus the existing
`VERSION_CONFLICT` retry, which keeps working for every resend.

### Tests

Jest (`sendOrchestrator.test.ts`, `draftStore.test.ts`, `DraftScreen.test.tsx`,
`OpenTableAndMenu.test.tsx`, `ConfiguratorAndReady.test.tsx`): a refused line with an offer does
not stop the next lines (three lines, the second refused: first and third sent, second `FAILED`
with the offer); the resend uses the same key and carries `serve_without`; offered ids already
agreed resend without a new question; new ids ask again about the new ones only; `409
SERVE_WITHOUT_STALE` retries plain once; a refusal with no offer stays "Agotado"; a dish in
`blocked_items` and `serve_without` is tappable with "Hoy sin: ..."; one in `blocked_items`
alone is greyed; a draft saved before this change loads.
Contract (new `servewithout.contract.test.ts`, with its own test dish, ingredient and
`can_omit` recipe line, all made as `manager` with `POST /menu/items` (`category_id`, `name`,
`price_cents`), `POST /inventory` (`name`, `base_unit_key`, `stock_quantity`) and `POST
/inventory/insumos-base` (`menu_item_id`, `inventory_item_id`, `quantity`, `can_omit`), removed
afterwards with `DELETE /menu/items/:id` and `DELETE /inventory/:id`; file in
`waiter/__contract__/`): short optional
ingredient gives `422` with `can_serve_without` carrying `available`; resend with
`serve_without` gives `201`, note "sin ...", `omitted_items` set, no stock movement for the
omitted ingredient (`GET /inventory/:id/movements`); a required short ingredient has no `can_serve_without`; `serve_without` for
an in-stock ingredient gives `409 SERVE_WITHOUT_STALE`; `GET /inventory/stock-check` lists the
dish in `blocked_items` and `serve_without`.

---

## Part 5: Receipt on screen when there is no printer

### Today on the phone

`printReceipt` (pay success screen button "Imprimir recibo", `PayScreen.tsx`), `printPreBill`
(ticket screen "Imprimir cuenta", `TicketExtras.tsx`) and `reprintTicket` (manager actions,
`ManagerActions.tsx`) show a toast and ignore the answer.

### Why it is wrong

When the owner sets `printing.mode` to `screen`, `POST /tickets/:id/print` and `POST
/tickets/:id/reprint` print nothing and answer `{ok: true, mode: 'screen'}` (`tickets.py`). The
web then opens a preview (`handlePrintResponse`, `ReceiptPreviewModal`); the phone says
"Impreso" and shows nothing. The reprint also differs in who approves it: the web asks a manager
PIN, calls `POST /auth/verify-pin`, and sends the returned `manager_id`; the phone sends its own
user id with no PIN, and the endpoint trusts the id in the body (see Open points).

### Target behaviour

1. The three calls read `data.mode`. When it is `'screen'`, open a **receipt sheet** and show no
   "Impreso" toast; otherwise behave as today (the other PR makes that message truthful).
2. The sheet calls `GET /api/v1/tickets/:id/receipt-preview?unpaid=<bool>&reprint=<bool>`
   (any logged-in role) with the flags of the action that opened it: pay screen
   `unpaid=false`; pre-bill `unpaid=true`; reprint `reprint=true`. Response `{width, lines}`,
   `width` 32, each line `{text, bold, double, align}`.
3. Render like the web `ReceiptPreviewModal`: white "paper", monospace, 32 columns wide
   (`whiteSpace` preserved; no wrapping or trimming of `text`), bold and double-size lines,
   `align` left / center / right, scrollable, one "Cerrar" button, title "Vista previa del
   ticket" (strings `receiptPreview.*`). No logo (the phone has none to draw; Calls made).
   While loading show the skeleton; on failure "No se pudo cargar el ticket." with a retry.
4. After pay: the existing success screen button opens the sheet (the web also waits for a tap
   and does not open it automatically).
5. Reprint asks the manager PIN like the web: PIN pad, `POST /auth/verify-pin` `{pin}` (`400`
   `{valid: false}` on a wrong PIN, `429` limited), then `POST /tickets/:id/reprint`
   `{manager_id}` with the returned `manager_id`. Errors: `401 UNAUTHORIZED` from reprint,
   `503` / `500` when the printer is down (as today).

### Tests

Jest: a response `{ok: true, mode: 'screen'}` from each of the three calls opens the sheet and
shows no success toast; `{ok: true}` shows the existing toast; the sheet requests the right
flags; lines render with bold / double / align; reprint calls verify-pin first and sends the
returned manager id, and a wrong PIN calls nothing else. Contract: with `printing.mode` set to
`screen` by `admin` (restored afterwards), `POST /tickets/:id/print` returns `mode: 'screen'`,
the preview returns `width` 32 and non-empty `lines` for `unpaid=true` and `unpaid=false`.

---

## Part 6: Smaller items

### 6a: find a ticket by receipt code (manager Tickets screen)

Target: a search field above the filter chips on `TicketsScreen.tsx`: "Buscar ticket por código
del recibo", placeholder "ej. 3FA9C2". On submit, strip `#` and spaces, upper-case; it must be
exactly 6 characters of `0-9A-F` (else show "El código son 6 letras o números del recibo, ej.
3FA9C2." without calling). Call `GET /api/v1/tickets/lookup?code=<code>`. Rows (newest first, at
most 20): `#<code>`, status, table code, customer, closed time, total, payment type(s),
"editado" when `edited_after_close`. Tap opens the existing ticket screen `/tickets/<id>`. When
the ticket is `CLOSED` and `can_edit_payment` is false, the row says "Caja ya cerrada: solo el
dueño puede editar el pago."; the payment edit itself stays on the ticket screen, already gated by
the other PR. "No hay ningún ticket con ese código." for an empty answer. Manager and owner only
(the screen already is).
Errors: `422 INVALID_CODE`, `403 FORBIDDEN`, `429` (30 per minute: "Demasiadas búsquedas,
espera un momento"). Types: `LookupRow` as the web's (`id, code, status, resource_code,
customer_name, opened_at, closed_at, total_cents, payment_type, payment_type_2, tip_cents,
edited_after_close, in_current_session, can_edit_payment`).
Tests: Jest: normalisation and validation in a model function; rows render; the owner-only
text. Contract: a closed ticket's code finds it, `#` and lower case work, 5 characters is `422`,
a waiter is `403`.

### 6b: delivery app on close (high-risk: payments)

Today the phone cannot open Rappi or Uber Eats orders (`OpenTableScreen` opens only `TABLE` and
`EXPRESS`; the delivery spec assumed it could), but it can open and close a delivery ticket that
was opened on the web: `PayScreen.tsx` forces `EXTERNAL` and sends no `app_total_cents`.
Target:
- `Ticket` type gains `delivery_app: 'RAPPI' | 'UBER_EATS' | null` and `app_total_cents`.
  Ticket header and pay screen show the app: "Rappi" or "Uber Eats" (`null` is Rappi, as the
  server backfills), with the order number (`rappi_order_id`). Success title becomes "<app>
  cerrada" style, strings from the web's `delivery.*`.
- The pay screen for a delivery ticket asks "Total del ticket de la app" (help: "Escribe el total
  que aparece en el ticket de <app>."), a required amount above 0, with the pad already used for
  cash. The close button stays disabled until it is above 0 ("Escribe el total de la app para
  cerrar."). If the amount is below the ticket total or above twice it, ask once to confirm
  ("El total de la app (X) es muy distinto al de la cuenta (Y). ¿Es correcto?"), as the web.
- Body: the existing `{payment_type: 'EXTERNAL', ...}` plus `app_total_cents`. (The web also
  sends `tendered_cents` and `tip_cents: 0`; the phone's `buildCloseBody` already sends `tip_cents: 0` and `expected_total_cents`, so keep
  today's body and add only the new field.)
- Errors: `422 INVALID_AMOUNT` (not above 0), `422 APP_TOTAL_DELIVERY_ONLY` (sent for a
  non-`EXTERNAL` payment: a bug if it happens).
- Follows the "For Girish" note of the delivery-apps spec. Editing the app total later stays on
  the web (manager PIN).
Tests: Jest: `buildCloseBody` for a delivery ticket carries `app_total_cents`; the close is
disabled at 0; the unusual-total confirmation both ways; the app name for each value and `null`.
Contract: closing a delivery ticket with `app_total_cents` stores it (`GET /tickets/:id`).

### 6c: waiting-list reorder up / down (managers)

Today the phone's waiting list (`WaitingScreen.tsx`, in the waiter group, also reachable by
managers) can add, seat and remove, but not reorder. Target: for `MANAGER` and `ADMIN` each row
gets "Subir" / "Bajar" icon buttons; "Subir" disabled on position 1, "Bajar" on the last row;
waiters do not see them. Request: `PATCH /api/v1/waiting-list/:id/move` `{direction: 'up' |
'down'}` (`400` for any other value, `403 FORBIDDEN` for a waiter, `404` if the entry left the
list), then refetch; the server renumbers and emits `waiting:update`. Strings from the web's
`waitingList.moveUp` / `moveDown`. Disable while a move is in flight (a double tap would move
two places).
Tests: Jest: buttons only for manager roles, first / last disabled, the request body, refetch.
Contract: move up then down restores the order; a waiter gets `403`.

### 6d: web strings snapshot stays in step

Today `mobile/src/i18n/web/es.ts` and `en.ts` are hand copies of `frontend/src/i18n`. Measured on
2026-12-20 by flattening both: web 754 keys, phone copy 315; 446 keys missing, 7 stale (old
`waitingList.*` keys), 3 changed (`waitingList.title`, `.add`, `.empty`). The mobile code
reaches these through the default `translation` namespace, so a missing key shows the key name.
Decision: a copy script and a test that fails on any difference.
- `mobile/scripts/sync-web-i18n.mjs` (same style as `sync-tokens.mjs`) writes both files as the
  one-line header comment plus the web file's text, unchanged; `package.json` script
  `"sync:i18n": "node scripts/sync-web-i18n.mjs"`.
- A Jest test (`src/i18n/__tests__/webSnapshot.test.ts`) reads `../frontend/src/i18n/{es,en}.ts`
  and the two copies and fails, naming the script, when the copy is not the header plus the web
  text. It skips with a visible message when `../frontend` does not exist (a build from `mobile/`
  alone).
- The mobile CI workflow only runs on `mobile/**`, so a web-only string change would not run the
  test. Add `frontend/src/i18n/**` to the `paths` of `.github/workflows/mobile.yml` (push and
  pull_request). `.github/` is a high-risk, human-reviewed path: this edit goes in its own small
  PR, called out as such.
- The first run of the script is its own commit in the 6d PR (a 446-key diff nobody should
  review line by line).
Tests: the test above is the check. Also `npx tsc --noEmit` (the files are plain objects) and a
one-time grep that no phone code relies on the 7 stale keys.

### 6e: loyalty lines (read-only) and close warnings

Target:
- `Ticket` type gains `loyalty_redemptions?: LoyaltyRedemption[]` (`id, reward_title,
  customer_name, kind, status, discount_cents, free_minutes, pool_saved_cents,
  waiting_for_item, products`). Where the phone shows a ticket's totals (`TicketTotals.tsx`),
  under the discount row, one line per redemption whose `status` is not `RELEASED`: "Recompensa:
  <customer> · <reward>" with the amount: for `kind` `POOL` the `pool_saved_cents` (no minus
  sign), otherwise `-discount_cents`; a badge for `UNCONFIRMED` ("sin confirmar"), `CONSUMED`
  ("ya usada"), `REVIEW` ("por revisar"); the hint "Agrega <products> para aplicar la
  recompensa" when `waiting_for_item`; "<n> min de billar gratis" for a live `POOL` reward with
  `free_minutes`. Amounts are display only: `discount_cents` on the ticket already includes the
  reward discounts, so nothing here changes the total. No buttons: applying, switching the unit
  and removing a reward stay on the web. The phone never shows `pin_hint` (the server sends the
  last two digits of the customer's PIN to every role; the web does not show it).
- `loyalty_warnings`: the close response (`POST /tickets/:id/close`) carries
  `loyalty_warnings: string[]` (Spanish sentences about rewards that were on the ticket and not
  used, so the customer keeps them). `ClosedTicket` gains `loyalty_warnings?: string[]`. The pay
  success screen lists them in a card that stays until the staff member leaves the screen (the
  web uses an 8-second toast, which a busy waiter would miss on a phone).
Tests: Jest: lines for each status and kind, `RELEASED` hidden, no `pin_hint` rendered, the
totals unchanged; the success screen shows warnings and nothing when absent. Contract: none (it
needs a loyalty server); covered by a fixture-based Jest test of the response shape.

---

## Calls made without asking

1. Part 1: the order is disposition, reason, PIN (the web asks the PIN first for voids and the
   reason first for discounts). On a phone a wrong PIN is common; this keeps the answers.
2. Part 1: the default disposition is "Se tiró", the server's own default.
3. Part 1: reasons are the web's Spanish lists, constants in one file, not translated.
4. Part 2: count mode never shows expected cash before the close, for the owner too (today's
   phone behaviour; the web shows it to the owner). Non-count mode shows it only to the owner.
5. Part 2b: only the owner pays pending tips on the phone (the server forbids a manager).
6. Part 2b: the phone does not print the tip slip, the envelope slips or the corte; the close
   keeps telling the manager to print them from the POS.
7. Part 3: the extra "who holds the pool table" request is made only for pool-table cards whose
   active ticket has its bill requested.
8. Part 4: the question is asked at send time per line, not when the dish is tapped; the menu's
   "Hoy sin: ..." line is the early warning.
9. Part 5: the receipt sheet has no logo; after pay the sheet opens from the existing print
   button, never automatically; reprint now asks a manager PIN like the web.
10. Part 6b: the phone does not gain "Orden Rappi / Uber Eats" buttons.
11. Part 6d: the first sync is a separate commit; the CI path filter change is a separate PR.
12. Each part is its own PR; 2a / 2b / 2c are three.

## Open points for CJ

1. **Cortesías (comps) are not on the phone.** The web's void sheet and the 100% discount hint
   point to "Cortesía". Part 1 words the hint as "usa Cortesía en la web". If staff should comp
   from phones, that is a new part (endpoint, reasons, PIN); not in this spec.
2. **Reprint trusts the body.** `POST /tickets/:id/reprint` takes `manager_id` from the request
   and only checks that this user is a manager; the phone sent its own id with no PIN. Part 5
   makes the phone do what the web does (verify the PIN first), which is not enforced by the
   server: any logged-in client can still send a manager's id. Fixing that is a backend change
   (verify a PIN or use the caller's role), not designed here.
3. **Pool table holder on the phone.** Part 3 step 4 spends one request per ambiguous pool card
   because `GET /resources` returns the newest OPEN ticket as `active_ticket_id`, bill requested
   or not. The same edge exists on the web floor. A small backend change (use `table_svc.holder`
   first in `resources.py`) would fix both and let the phone drop the extra request. High-risk
   file (tickets and tables); CJ's call, not required for this spec.
4. **Tip slip after a phone close.** The web prints the signed tip distribution at close. The
   phone cannot, and `GET /cash/sessions/:id/slips` returns only the envelope and what stays.
   Today's phone close already has this gap. Decide whether a manager closing from a phone must
   go to the POS to print the tip slip (this spec assumes yes, with the hint).
5. **Fallback for Part 2.** If CJ prefers it, replace 2b and 2c by "ciérrala desde el POS" on
   phones (Approaches, Part 2 (a)); 2a still ships.
6. **Servicing older servers.** The spec makes every new field optional. Please confirm which
   migration the bar server is on before 2c (061), 2b (062) and Part 4 (066) are shipped to
   phones; the contract tests need 066 or later.

7. **6d makes mobile CI depend on web strings.** With `frontend/src/i18n/**` in the mobile
   workflow paths, any web PR that adds a string fails mobile CI until someone runs `npm run
   sync:i18n` in `mobile/`. That is a cost on your workflow. Alternative: skip the path filter and
   accept that drift is caught on the next mobile PR. Your call; 6d ships either way.

## Left to the builder

File and component names for the new sheets (`ReceiptSheet`, `ServeWithoutSheet`,
`CashEntrySheet`, `PendingTipsCard`); exact Spanish wording beyond the strings quoted here (both
languages, same tone as the existing `mobile.ts` blocks); where the pending-tips card sits on the
cash screen; the knapsack implementation detail in `pickPieces` as long as the fixtures in 2b
pass and it matches the web's results on the same inputs.
