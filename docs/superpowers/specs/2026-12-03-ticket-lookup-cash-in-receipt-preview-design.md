# Ticket lookup, cash put into the drawer, receipt on screen: design

Date: 2026-12-03. Choices made by CJ in conversation on that date.
Four parts. Each ships as its own pull request, in the order A, B, D, C. D
builds on B (both change the close and the expected cash). C is independent
and can move first if a sales demo is close. All four touch high-risk areas
(payments, cash sessions, printing at close), so each PR calls that out for
human review (see `CLAUDE.md`).

---

## Part A: find a ticket by the code on its receipt, and fix its payment

### Why

A waiter or manager sometimes closes a ticket with the wrong payment method
(cash instead of card, or the reverse). "Editar Pago (PIN)" already exists, but a
manager can only reach it for tickets of the register session that is still
open (Caja, tab Tickets). Once the register closes, there is no way to find the
ticket. CJ wants managers to find a ticket from the printed receipt.

### What exists

- `POST /api/v1/tickets/<id>/edit-payment` (`backend/app/api/tickets.py`,
  `edit_payment`): closed tickets only, manager or owner, manager PIN and a
  reason required, audit row `TICKET_EDIT_PAYMENT`, sets `edited_after_close`.
  Today it allows any closed ticket, of any session.
- Every receipt already prints `#` plus the last 6 characters of the ticket's
  UUID, uppercase, for example `#3FA9C2`. The live printer path is
  `format_receipt_escpos` (`scripts/print_agent/print_agent.py:480`, reached
  from `/print` through `print_receipt_html` on Windows). The Mac preview
  (`format_receipt_html`, line 261) prints it too. All receipts printed so far
  carry it.

### Decisions (CJ)

- Search uses this existing 6-character code. No new number, no change to the
  print agent on the bar PC.
- A ticket closed inside the register session that is open now: a manager (PIN
  and reason, as today) or the owner may edit its payment.
- Any other closed ticket (its session is closed, or no session is open): the
  owner only. Changing it changes a closed night's expected cash and over/short.

### Design

- "In the current session" means: a session is OPEN and
  `ticket.opened_at >= session.opened_at`. This is the rule `_build_summary`
  uses to put a ticket's money in a session (a ticket opened at 23:00 Sunday
  and closed at 01:00 Monday belongs to Sunday). So a manager can only change
  money that belongs to the drawer still open. The Tickets tab lists by
  `closed_at`, so an overnight ticket opened before the last close and closed
  after the new opening shows in the tab but is owner-only. (Builder's
  decision, recorded here.)
- `edit_payment` enforces the rule, keyed on the logged-in role (the JWT), not
  on whose PIN was typed. A manager who types the owner's PIN still gets the
  403. Order of checks: role, reason, load the ticket (no lock), session rule,
  then the PIN, then lock and re-check the status. A manager outside the
  current session gets 403 `OWNER_ONLY_CLOSED_SESSION` with the message
  "Este ticket es de una caja ya cerrada. Solo el dueño puede editar su pago."
  and no `TICKET_EDIT_PAYMENT_BAD_PIN` noise. The owner keeps the PIN and
  reason requirement.
- New `GET /api/v1/tickets/lookup?code=3FA9C2`, manager or owner.
  - Normalize: strip `#` and spaces, uppercase. Must then be exactly 6
    characters of `0-9A-F`, else 422 `INVALID_CODE`.
  - Match `upper(right(id, 6)) = code` on all tickets (open and closed), newest
    first (by `opened_at`), at most 20 rows. More than one match is possible and
    is shown as a list. No index: a full scan is fine at a bar's size.
    Rate limit 30 per minute.
  - Each row: `id`, `code`, `status`, `resource_code`, `customer_name`,
    `opened_at`, `closed_at`, `total_cents`, `payment_type`, `payment_type_2`,
    `tip_cents`, `edited_after_close`, `in_current_session`,
    `can_edit_payment` (for the caller, by the rule above).
  - Blind count: a manager can already open any single ticket and see its
    payment and total. Lookup needs an exact code, so it cannot be used to list
    a session's tickets and rebuild the expected cash.
- `GET /api/v1/tickets/<id>` adds `code` and `can_edit_payment` (for the
  caller; always false for a waiter). Unknown fields are ignored by the
  mobile app.
- Frontend:
  - Caja, tab Tickets: a search box "Buscar ticket por código del recibo
    (ej. 3FA9C2)" above the list. Results show the same buttons as the list.
    When `can_edit_payment` is false, the row says "Caja ya cerrada: solo el
    dueño puede editar el pago."
  - Ticket page and the Caja ticket list show the code `#3FA9C2`, so the
    manager can match it with the paper receipt.
  - The ticket page shows "Editar Pago (PIN)" only when `can_edit_payment`.
- Not changed: editing items, totals, discounts or pool time still needs
  "Reabrir".

### Tests (backend, plain-script style)

Lookup: code with `#` and lowercase works; 5 or 7 characters, or a non-hex
character, gives 422; a waiter gets 403; two tickets with the same last 6
characters both come back, newest first; `can_edit_payment` is right for a
manager and the owner, in and outside the current session. Edit payment: a
manager in the current session succeeds; a manager on a ticket from a closed
session gets 403 `OWNER_ONLY_CLOSED_SESSION` and nothing changes; the same
manager typing the owner's PIN still gets 403; an overnight ticket (opened
before the last close, closed after the new opening) is owner-only; the owner
succeeds on an old ticket; the owner succeeds when no session is open; the
audit row is unchanged in shape. The existing `test_delivery_apps` edit-payment
checks must keep passing unchanged.

### Tell Girish

If the mobile app calls `edit-payment`, a manager editing a ticket from a
closed session will now get 403 `OWNER_ONLY_CLOSED_SESSION`.

---

## Part B: cash put into the drawer ("Entrada de efectivo")

### Why

Bar policy: all tips, card tips included, are paid in cash from the drawer at
close. On a slow or card-heavy night, the tips use up part of the $2,000
drawer fund, or the drawer cannot even cover them ("No alcanza para pagar todas
las propinas: faltan $X. Avísale al dueño."). The owner then puts money in from
the safe. The POS has no record for money going INTO the drawer, so it shows up
as an unexplained difference at the next opening or as a shortage at close.

### What exists

Expected cash = opening fund + cash sales + cash tips − cash expenses − all
tips paid (`_build_summary`, `backend/app/api/cash_session.py`). Expenses are
recorded on the open session (`POST /cash/current/expenses`, manager or owner).
The close suggests what stays (the fund, or everything when there is less) and
the rest goes to a numbered envelope.

### Decisions (CJ)

A manager or the owner records it, confirmed with a manager PIN. The owner sees
every entry in the Caja history.

### Design

- Model `CashEntry` (`backend/app/models/cash_session.py`, next to `Expense`)
  and migration `061_cash_entries.sql` (copy the shape of 060: BEGIN/COMMIT,
  guard on 060, `CREATE TABLE IF NOT EXISTS`, inserts its `schema_migrations`
  row). `init-db` runs `db.create_all()` (`backend/app/__init__.py:167`) before
  the migrations, so on a fresh database the model creates the table first. The
  model and the SQL must define the same table, and 061 must succeed when the
  table already exists. Table `cash_entries`: `id` (uuid text), `session_id`
  (FK `cash_sessions`), `amount_cents` integer > 0, `source` text in (`SAFE`,
  `OWNER`, `OTHER`), `note` text not null and not blank, `created_by` (FK
  `users`), `authorized_by` (FK `users`, whose PIN was typed), `created_at`.
- `POST /api/v1/cash/current/entries`, manager or owner, body
  `{amount_cents, source, note, pin}`. `amount_cents` must be a real integer
  (not bool, float or text), 1 to 100,000,000. `note` stripped, 1 to 500
  characters. PIN checked with `verify_manager_pin`. Wrong PIN: 401, audit
  `CASH_ENTRY_BAD_PIN`. Only on the OPEN session (404 `NO_OPEN_SESSION`
  otherwise). Audit `CASH_ENTRY_ADDED`.
- `GET /api/v1/cash/current/entries`, manager or owner.
- `DELETE /api/v1/cash/entries/<id>`, owner only (open or closed session),
  audit `CASH_ENTRY_DELETED` with the row as `before`. Managers cannot delete
  (a mistake goes to the owner), so an entry cannot quietly disappear. This is
  stricter than expenses, on purpose.
- Fraud check: an entry RAISES the expected cash, so a fake entry makes a
  shortage bigger. It cannot hide missing money. The risk is the other way:
  money handed over with no entry. The owner sees every entry in the history,
  so an owner who hands over cash can check it was recorded.
- The safe: the POS only logs collections from the safe (`safe_collections`,
  the owner's pickups). It keeps no safe balance, so a `SAFE` entry is a label
  and does not double-count anything.
- Expected cash adds the entries: `... − all tips paid + cash entries`. The
  summary gains `cash_in_cents` and the entry list. A manager sees the entries
  during a blind count: they typed them, and they do not reveal the expected
  cash.
- Close screen: the "faltan $X" text adds "Si el dueño pone efectivo,
  regístralo en 'Entrada de efectivo' y vuelve a contar."
- Refill at opening, written in the procedure and shown as help text: count the
  drawer and open the register first, then put the refill in and record it as
  an entry. The opening difference (opening count − last "queda en caja") stays
  honest.
- Owner views: the Caja history session detail lists the entries. The daily
  email report shows a line "Entradas de efectivo" when there are any.
- Frontend: Caja page, next to Gastos: "Entrada de efectivo" with amount,
  source (Caja fuerte / Dueño / Otro), note, PIN. Strings in `es.ts` and
  `en.ts`.

### Tests

Expected cash with and without entries; 0, negative or non-integer amount gives
422; blank note gives 422; bad source gives 422; wrong PIN gives 401 and writes
`CASH_ENTRY_BAD_PIN`; no open session gives 404; a waiter gets 403; a manager
cannot delete, the owner can, and it is audited; the closed session's summary
still includes its entries; the migration applies twice without error, and
also after `db.create_all()` already made the table.

### Tell Girish

The phone close shows expected cash from the backend, so it includes entries
automatically. The phone cannot add entries; that would need a form calling
`POST /cash/current/entries`.

---

## Part D: tips the drawer cannot pay are carried over ("propinas pendientes")

### Why

On a slow night or week nobody may be able to refill the drawer (Part B). When
the drawer cannot cover the tips, the close today takes out everything and
shows "faltan $X", and then:

1. Staff are paid less than they are owed, and the POS keeps no record of the
   $X still owed.
2. The expected cash subtracts ALL tips, so the close shows a surplus of
   exactly $X. The owner's report reads "sobrante" for money owed to staff.

A small drawer alone is not a problem: each night is measured from its own
opening count, so it creates no false shortage.

### Decision (CJ)

Carry the unpaid part over automatically. The next close pays the pending tips
first, then that night's tips, until the debt is cleared. The owner sees the
running balance.

### Design

- Each close stores: tips due (that night's tips + the pending balance carried
  in), tips paid from the drawer, and the pending balance after the close.
  Each figure is also split floor / bar / kitchen with the tip distribution
  percentages in force at that close. The pending balance carried into a
  session is the balance after the previous close.
- Paying order at close: pending tips first (oldest debt), then the night's
  tips. The close screen shows "Propinas pendientes de noches anteriores: $X"
  inside the tips to pay.
- Tips may be left unpaid only when no bill or coin left in the drawer can
  pay part of them: the drawer is empty, or every piece left is bigger than
  the unpaid amount (no change; for example tips $150 with two $100 bills
  pays $100 and $50 stays pending). The close sends the tips paid; the
  backend checks `paid <= due` and, when unpaid tips are at least the
  smallest coin, refuses the close if a piece left in the "after tips" count
  is not bigger than them. This stops a manager from leaving tips unpaid
  while keeping cash that could pay them. The existing centavos rule stays
  as it is (centavos that coins cannot pay stay in the drawer and are not a
  debt).
- Expected cash subtracts the tips PAID, not the tips due: opening fund + cash
  sales + cash tips − cash expenses + cash entries − tips paid. The false
  surplus disappears.
- While the register is still open, the tips paid are not known yet, so the
  POS projects them: the close will pay what the drawer holds, never more than
  is due, and the rest becomes pending (unpaid tips below the smallest coin
  count as paid, as at the close). This applies only with the count by bill
  and coin on; without it the close pays everything due, and so does the
  projection. Expected cash on an open register subtracts
  this projection, not everything due (CJ's hand check: fund $800 and card tips
  $985.20 showed "expected −$185.20"; now $0, with $185.20 to stay pending).
  Only the owner sees the projection ("Quedarán pendientes (estimado)"), because
  it reveals the expected cash during the manager's blind count.
- Owner action "Pagar propinas pendientes" (owner only, PIN, amount, note,
  audited): the owner pays some or all of the pending balance from outside the
  drawer, for example at the end of the week. It lowers the balance and does
  not touch any drawer.
- Owner views: the pending balance in the Caja history and in the daily
  email report, with the floor / bar / kitchen split.
- Old closes and the legacy close (the "count by bill and coin" switch off,
  or the phone's close): treated as all tips paid, which is today's behavior.
  Carrying over works only with the count by bill and coin on.
- Storage (new columns or a small table, in migration 062) is left to the
  plan. Same `create_all` rule as Part B: the model and the SQL must match.

### Tests

A night where the drawer covers the tips stores pending 0 and expected cash is
unchanged from today. A night that cannot cover them stores the right pending
balance and split, and over/short is 0 when the count is right. The next close
pays pending first and carries any rest. A close that leaves tips unpaid but
keeps cash in the drawer is refused. The owner payment lowers the balance, is
owner-only, needs the PIN and is audited. A legacy close counts all tips as
paid.

### Tell Girish

The phone's close (old order: pay tips, then count) is treated as all tips
paid. To carry tips over from the phone, the app must send the tips actually
paid, as the web close does.

### Addendum (CJ, 2026-12-03, after testing the copy)

- **Paying pending tips from the drawer.** "Pagar propinas pendientes" asks where the
  cash comes from: "De la caja de hoy" (only while a register is open) or "De fuera"
  (the owner's pocket or the safe, as before). From the drawer, the payment counts as
  cash out of that register: expected cash subtracts it, and the summary, history and
  printed corte show it. CJ chose this after paying pending tips with cash from the
  night's sales, which the POS had no way to record.
- **Clear history.** A closed night's "pending left" is what was owed when THAT night
  closed. The history labels it "Quedaron pendientes al cerrar" and shows the current
  balance next to it ("Saldo pendiente hoy"), so a paid debt does not look unpaid.

---

## Part C: receipt on screen when there is no printer

### Why

CJ demos the POS on his Mac, which has no thermal printer and no print agent.
A customer may also start before buying a printer. Today "Imprimir" fails with
no agent. The agent's Mac mode opens an HTML page on the computer that runs the
agent, not on the customer's screen, and kitchen slips do not render correctly
in that mode.

### Decisions (CJ)

A "Vista previa" inside the POS, plus a setting so that "Imprimir" shows the
preview when the bar has no printer.

### Design

- Setting `printing.mode`: `printer` (default) or `screen`. Owner only, in
  Configuración. Managers already can't write general settings
  (`settings.py`), but `put_setting` accepts any value, so it gets a check
  that allows only these two values (same pattern as
  `cash.count_by_denomination`). Add `'printing.mode': 'printer'` to the
  settings defaults, and a `get_str(key, default)` to `settings_svc` (it has
  only `get_bool` and `get_int`).
- Backend `receipt_layout_svc.render(payload, unpaid, reprint)` returns the
  receipt as lines `{text, bold, double, align}`, 32 characters wide, the same
  layout as the agent's `format_receipt_escpos` (58 mm paper). It is a port of
  that function, including its English labels and date format, `two_col`
  truncation and CP850 character replacement. The input is the same
  `_print_payload(ticket)` the print endpoint sends.
- Header: the agent hard-codes "BOLA 8 POOL CLUB" (`print_agent.py:512`). The
  preview uses the venue name from `venue_svc` instead, because CJ demos it to
  other pool halls. The printed receipt keeps the agent's header until the
  agent is updated on the bar PC (a separate, later task).
- `GET /api/v1/tickets/<id>/receipt-preview?unpaid=true|false&reprint=true|false`,
  any staff (the same as printing). Returns `{width: 32, lines}`. The frontend
  draws the logo with its existing `venueLogo()`. Works in both modes.
- Drift guard (test): load `scripts/print_agent/print_agent.py` with
  `importlib`, as `backend/tests/test_modifier_promotions.py` already does
  (Flask is installed in CI). Set `DISABLE_LOGO=1` so no logo raster is in the
  output. For several fixture payloads (cash, card, split, tip, discount,
  promotion, pool time, pre-bill, reprint), parse the bytes of
  `format_receipt_escpos` (not the legacy `format_receipt`) one by one: drop
  the control sequences, keep bold, double size and alignment, decode CP850,
  split into lines. Compare with `render`, line by line, text and style,
  skipping only the venue header lines. If the agent's layout changes, this
  test fails until the preview is updated too.
- In `screen` mode:
  - `POST /tickets/<id>/print` creates no print job and returns
    `{ok: true, mode: 'screen'}`. Every place in the frontend that prints a
    receipt opens the preview when it sees `mode: 'screen'` (ticket page print
    and reprint, floor map pre-bill, Caja ticket list, the print retry banner).
  - Reprint keeps today's manager PIN and audit, as with paper: a duplicate
    bill on a screen can still be shown to a customer.
  - `settings_svc.should_print()` returns false, so the backend sends no
    kitchen or bar chits to the agent and emits no `print:failed`. This one
    change covers both chit paths (automatic and the queue's "print" button).
    The KDS screens are not affected.
- In `printer` mode: when a receipt print fails (RECEIPT or REPRINT, which
  carry a ticket), the error banner adds "Ver en pantalla".
- Frontend `ReceiptPreviewModal`: white paper, 58 mm wide look, monospace, 32
  columns, bold and double-size lines, logo on top when the venue has one.
- Out of scope: the close slips (envelope, "queda en caja").

### Tests

The drift guard above; preview endpoint auth (a waiter may preview, like
printing); the setting is owner-only and accepts only the two values; in
`screen` mode an item sent to the kitchen makes no call to the agent and no
`print:failed`, and `POST /print` returns `mode: 'screen'` with no print job;
in `printer` mode nothing changes. The frontend has no test runner, so the
modal and the call sites are checked by `npm run build` and by hand.

### Tell Girish

In `screen` mode `POST /tickets/<id>/print` answers `{ok: true, mode:
'screen'}` and prints nothing. The app does not print receipts today, so
nothing breaks.

---

## Approaches considered

| Part | Chosen | Not chosen, and why |
|---|---|---|
| A | Search by the 6-character code already printed | A new 5-digit number: needs a manual print agent update on the bar PC, and old receipts lack it. Both: more work for little gain. |
| B | A new `cash_entries` record that counts in expected cash | Negative expenses: confusing in every expense report. A note-only procedure: the difference stays unexplained in the numbers. |
| D | Carry unpaid tips over automatically, paid first at the next close | Record only, owner pays by hand: the debt is visible but nothing pays it down. Change the tip policy: a business decision CJ did not take. |
| C | In-POS preview, backend port of the agent layout plus a drift test | Running the agent on the Mac: shows only on that Mac, chits render wrong, nothing for customers. A frontend-only layout: no way to test it against the agent, so it drifts. |

## Anti-goals

- Printing never blocks closing a ticket or the register.
- Nothing here weakens the blind count.
- No change to the print agent on the bar PC.
- `mobile/` is not changed.

## Calls made after the builder check (for CJ to confirm while reading)

1. A manager may edit only money that belongs to the drawer still open
   (ticket opened in the current session). An overnight ticket that crossed a
   register close is owner-only.
2. "Owner only" means the owner is logged in. A manager typing the owner's PIN
   does not unlock it.
3. Cash entries: any manager PIN, as chosen. A fake entry raises the expected
   cash, so it cannot hide a shortage.
4. The preview shows the venue's own name, not "BOLA 8 POOL CLUB". The paper
   receipt keeps the agent's header until the agent is updated.
5. In screen mode, reprint still needs the manager PIN and is audited.
6. Only the owner can delete a cash entry, also on a closed night, and it is
   audited.
7. Tips can be left unpaid only when no bill or coin left in the drawer can
   pay part of them (empty drawer, or no change: every piece left is bigger
   than what is owed). Otherwise the close is refused.
8. The owner can pay pending tips from outside the drawer ("Pagar propinas
   pendientes"), for example at the end of a week.
9. Carrying tips over needs the "count by bill and coin" switch on. With it
   off, and for the phone's close, all tips count as paid, as today.

## Left to the builder

Component names and placement inside the Caja page; exact wording of help
texts beyond the strings above (both languages); the fixture payloads for the
drift test.
