# Loyalty rewards from frequenteasy in the POS

Status: draft for CJ's approval (2026-12-02); builder check done. Source: the proposal "Integración POS y
frequenteasy" (1 Dec 2026, https://claude.ai/artifact/8jnCdmMJTKcFTWVYxHi8nt). Never touch
`mobile/` (Girish's). Never change the `jpicos2101/pagina-bola8` repository (frequenteasy):
its owner builds that side from the contract in this document.

## Why

frequenteasy is the loyalty system Bola 8 uses: a customer scans a QR on each visit, and
after N visits can redeem a reward ("2ª bebida gratis"). Today that reward never reaches the
POS: nothing connects the two systems, so the manager has to remember and recalculate it by
hand, or it is not given at all. CJ wants a redeemed reward to become a discount on the POS
ticket without the manager doing math, and without anyone being able to give a reward that
was not redeemed.

## Decisions CJ made

- **The POS decides what each reward gives (option A).** frequenteasy keeps the reward as
  text for the customer and never sees the POS menu. In the POS, the owner links each
  frequenteasy reward once to what it gives (an item, free pool time, or a discount). The POS
  checks availability when the PIN is entered. Rejected: B (frequenteasy holds a copy of the
  menu; two systems drift, a renamed item breaks promised rewards); C (PIN only, staff pick
  the discount by hand; no control) — For outages, the reward is applied unconfirmed and confirmed later (goal 11).
- **frequenteasy's side is built by its owner (option a).** This document fixes the API
  contract the POS needs. CJ sends it to the owner. The POS is built and tested against a fake
  frequenteasy that follows the contract, and switched to the real one when it exists.
- From the proposal (accepted as written): the redemption happens in frequenteasy with the
  button that exists; the POS never redeems or counts visits; the POS keeps no customer
  database; the 6-digit PIN is the base of the contract; link when the table is assigned,
  compute at print/close; a voided ticket gives the reward back; without internet the sale
  never stops.

## Goals

1. **Settings (owner only)** — Configuración → Lealtad: on/off (off by default; the POS is
   sold to other pool halls), frequenteasy address (URL), API key (write-only: saved, never
   shown again, only "configurada ✓" and "Cambiar"), and "Probar conexión".
2. **Reward links (owner only)** — same screen: the list of frequenteasy rewards
   (`GET /recompensas`), each with what it gives in the POS, or "sin ligar". A reward gives
   exactly one of:
   - **Producto**: one unit of an item from a chosen set (items or a category), at 100% off
     or a fixed amount off ("una cerveza nacional gratis", "$30 en cualquier cóctel");
   - **Tiempo de billar**: N free minutes on the ticket's pool timer;
   - **Descuento a la cuenta**: a percentage or fixed amount off the ticket, with a maximum
     in pesos. Claude's call: it is taken from the same base as today's manual discount (food
     and drinks, not pool time), after promotions and before the manual discount, and the
     peso maximum caps the reward alone.
   A reward that frequenteasy no longer lists shows as "ya no existe en frequenteasy" and can
   be removed.
3. **PIN on the ticket (manager or admin)** — on an open ticket, a "Recompensa" button
   opens a PIN field (6 digits). The POS looks the PIN up, then shows
   `María López · 2ª bebida gratis` with **Aplicar** / **Cancelar**. The proposal places this
   "when the table is assigned"; the ticket screen right after opening the table is that
   moment, and the button stays available while the ticket is open (a customer can arrive
   with the PIN later). Waiters never see the button.
4. **Refusals, in Spanish, with the reward left pending in frequenteasy:** wrong PIN; PIN
   already applied to another ticket; expired or cancelled; reward not linked in the POS
   ("Liga esta recompensa en Configuración → Lealtad"); the reward's item is inactive or not
   available by the same rules the POS uses when an item is added ("No hay disponible: …").
5. **Applying** — confirming calls `aplicar` with the ticket reference and stores the
   redemption on the ticket (redemption id, customer name, reward text, what it gives). The
   ticket shows a line "Recompensa: María López · 2ª bebida gratis" and the discount once it
   can be computed. Several redemptions can sit on one ticket (one per PIN).
6. **The discount** is computed by the POS like a promotion, **once per redemption**:
   - Producto: on one eligible unit on the ticket. If several eligible units exist, the
     manager picks which one in the reward line (default: the first one added). If none is on
     the ticket yet, the line says "Agrega el producto para aplicar la recompensa".
   - Tiempo de billar: free minutes on the ticket's timer, like the existing free-minutes
     promotion.
   - Descuento a la cuenta: off the ticket total, capped.
   Printed bills and the ticket show it as a discount named after the reward.
7. **Closing the ticket** (normal close with payment, and staff close) consumes every applied redemption (`consumir`). A redemption whose
   discount could not be used (no eligible item at close) is given back (`liberar`) instead,
   and the close screen says "La recompensa de María López no se usó: se regresó al
   cliente".
8. **Giving back** — cancelling the ticket, a force-close of a stuck tab, "clean ghosts", or
   a ticket that closes itself empty after a voided timer (Claude's call: none of these is a
   paid bill, so the reward goes back to the customer), or the manager removing the reward line, calls
   `liberar`. Voiding the item that carried the discount puts the reward back to "waiting for
   an item" (no call to frequenteasy).
9. **Reopening a closed ticket** (Claude's call): the reward stays consumed and its discount
   stays fixed on the ticket as it was at close, even if the correction voids its item. No call
   to frequenteasy and no change to the contract. The reward line shows "ya usada".
10. **Rewards are refused** on delivery and staff tickets, and a free-minutes reward is
    refused on a ticket without a pool table (Claude's calls). A free-minutes reward that saved
    nothing by close is given back. Free minutes are recorded with their peso value so the
    reports have a number.
11. **frequenteasy down or slow** (CJ chose: apply without confirmation, confirm later) — the
    PIN lookup waits at most a few seconds, then says "frequenteasy no responde". The manager
    (never a waiter) can then pick the reward from the POS's saved copy of the reward links
    (kept from the last successful `GET /recompensas`). The POS applies that reward's discount
    exactly as in goal 6, marked "sin confirmar" on the ticket, with an audit row. In the
    background the POS keeps trying: look up the PIN, check it is the same reward, `aplicar`,
    and `consumir` if the ticket is already closed. If frequenteasy then says the PIN does not
    exist, is already used, expired, or is a different reward, the discount stays on the
    (possibly closed) ticket and the case goes to a "Recompensas por revisar" list for the
    owner, with ticket, PIN, manager and amount. Today's manual percentage discount stays
    available as it is, but is not the reward fallback.
12. **Never blocking the bar** — `aplicar` happens while the manager waits (the PIN screen);
    `consumir` and `liberar` never block closing or cancelling a ticket: they are recorded and
    sent in the background, retried until frequenteasy accepts them.
13. **Audit and reports** — every link, give-back and offline fallback writes an audit row.
    Reward discounts appear in the reports' discounts under their own label ("Recompensa de
    lealtad"), visible to the owner only, like other discount figures.

## API contract (for the frequenteasy owner)

Proposed shapes. The owner may adjust names; the meaning must stay. Base URL and key are
per business. All calls come from the POS backend, never a browser.

- Auth: header `Authorization: Bearer <api key>`. A key acts only on its own business's
  data. Unknown or revoked key: 401.
- Errors: JSON `{"error": "<CODE>", "message": "<texto en español>"}`.
- `GET /recompensas` → `[{"id", "titulo", "activa"}]` (loyalty promotions of the business;
  open promotions without a customer are out of scope).
- `GET /canjes/por-pin/{pin}` → `{"id", "pin", "estado", "cliente": {"nombre"},
  "recompensa": {"id", "titulo"}, "venceEn", "referenciaExterna"}`. 404 `PIN_NO_ENCONTRADO`
  (rate-limited per key: 429 `DEMASIADOS_INTENTOS`).
- `POST /canjes/{id}/aplicar` body `{"referenciaExterna": "<ticket id>"}` → the redemption
  with `estado: "aplicado"`. Idempotent for the same reference; 409 `YA_APLICADO` for a
  different one; 409 `NO_PENDIENTE` when expired or cancelled.
- `POST /canjes/{id}/liberar` → back to `pendiente` (idempotent; 409 if already consumed).
- `POST /canjes/{id}/consumir` → `consumido` (idempotent). **Addition to the proposal**: its
  state diagram has "cerrar ticket → consumido" but no route for it. Without it, an applied
  redemption on a closed ticket would stay "aplicado" forever.
- `GET /canjes?estado=pendiente` stays optional; the POS does not use it.
- States and expiry as in the proposal: pendiente → aplicado → consumido; aplicado → pendiente
  on liberar; only pendiente expires (04:00 Mexico time, configurable per business) or is
  cancelled, and both give the reward back to the customer.

## Non-goals

- Redeeming, counting visits, or showing customers in the POS.
- Any change to frequenteasy or its repository.
- The mobile app (Girish): it shows the discount through ticket totals as today; PIN entry is
  web only. Tell CJ what Girish would need (a PIN field calling the same endpoint).
- Open promotions (generic QR without a customer) and the optional pending list.

## Anti-goals

- A reward discount reaches a ticket without a PIN: through waiters, the existing "accept
  promotion" button, a reopened or copied ticket. (An unconfirmed reward during an outage is
  allowed for managers only, and is always confirmed later or listed for the owner.)
- One redemption discounts more than once (two items, two tickets, a ticket split/move).
- An outage or slow answer from frequenteasy stops a ticket from opening, closing, printing
  or being cancelled.
- The API key shows up in a page, the settings API, logs, Slack, exports or the factory
  template.
- A customer loses a reward because the POS failed: every path that does not use the reward
  ends in `liberar`.

## Constraints

- High-risk areas (CLAUDE.md): a migration (new table for ticket redemptions, link table,
  background-call queue), billing/discount totals, ticket close and cancel, settings. Call them
  out in the PR; a human reviews.
- Schema only through a new `backend/migrations/sql/NNN_*.sql` in `manifest.txt`; money in
  integer cents; check `init-db` does not re-create anything the migration changes.
- Backend calls frequenteasy with a short timeout (a few seconds); no new dependency if the
  standard library or `requests` (already used?) covers it — builder checks.
- Settings: the API key lives in the `settings` table but the settings API never returns it
  (same pattern as the `license.*` keys), and `scripts/deploy/factory_template.sql` clears it.
- Business day and times in the venue timezone (`venue_svc`).
- UI text in both `frontend/src/i18n/es.ts` and `en.ts`; Spanish first.
- Tests are plain scripts against a fresh scratch database, added to
  `backend/tests/ci_suite.txt`; frequenteasy is replaced by a fake in tests (no network).

## Approaches considered

- **A. POS defines what a reward gives (chosen).** One link screen in the POS; availability
  and prices stay in the POS.
- B. frequenteasy holds the menu. Rejected: two copies of the menu drift; frequenteasy has
  no menu model; its other businesses have no POS.
- C. PIN proves the reward, staff discount by hand. Rejected (no control). For outages CJ
  chose "apply without confirmation, confirm later" over today's manual percentage discount
  (the manager would have to turn a drink price into a percentage, and the reward could be
  lost or given twice).
- Where the discount lives: reuse a `Promotion` with "requires confirmation" (rejected:
  waiters can accept those, and they apply to every matching item) versus its own redemption
  record that the totals add once (chosen).

## Left to the builder

- Table and column names, the shape of the background-call queue and its retry timing (it
  must give up only after the owner can see it in the offline list).
- How the discount plugs into `recalculate_totals` and the promotions engine, as long as it
  is once per redemption, never stacks twice on one unit, and survives item moves and ticket
  transfers (a move carries the redemption with its unit or leaves it waiting).
- The exact PIN-attempt limit on the POS side (e.g. 5 wrong PINs per user per 10 minutes)
  in addition to frequenteasy's.
- Layout of the Lealtad screen and the reward line on the ticket (follow the existing
  Configuración and promotions screens).
- The fake frequenteasy for tests and for local trials (a tiny server that follows the
  contract, so CJ can try the flow before the real API exists).

## Addendum (2026-12-02, after CJ's trial): knowing when rewards change

CJ's trial showed a reward linked to the wrong product with nothing on screen to say so, and
that nobody learns about a new or changed frequenteasy reward until a PIN is refused at the
bar. CJ approved:

- **A. Clear links.** A product link names its items or category everywhere it shows (the
  Lealtad list and a ticket's reward line "Agrega Bohemia Clara para aplicar la recompensa").
  The POS keeps the reward's name from when it was linked; when frequenteasy's name differs,
  the list says "Antes se llamaba «…». Revisa la liga." Saving the link, or the owner's
  "Está bien", takes the new name.
- **B. Background check.** Once an hour (always scheduled, does nothing while loyalty is
  off) the POS fetches `GET /recompensas` and saves the copy. From that copy, never from a
  live call, it computes the notices: active rewards with no link ("nuevas sin ligar"),
  links whose name changed, and links whose reward no longer exists. The owner's daily email
  lists them.
- **Ribbon.** A strip under the top bar, for managers and the owner only, while any notice
  is open: "🎁 frequenteasy: 2 recompensas nuevas sin ligar · 1 cambió de nombre". The owner
  gets "Revisar" (to Configuración → Lealtad). A manager gets "Avisa al dueño" and "Ver", and can
  hide the ribbon for the session; the owner cannot hide it. Polled every 5 minutes.
- **Managers see, only the owner edits** (CJ's choice): managers get the Lealtad reward
  list read-only (no address, key, links or buttons). Rejected: managers linking new rewards,
  or editing all links (a manager could link a cheap reward to an expensive bottle).
