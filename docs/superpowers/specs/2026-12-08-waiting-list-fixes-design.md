# Waiting list fixes: no second tab from the floor map, Spanish labels, tests

Status: approved by CJ 2026-12-08.

## Why

The waiting list ("Lista de espera" on the floor map) was used for a few
nights in April and then dropped because of bugs. The November fixes were
checked on 2026-12-08 on a test copy (22 API checks, 22 browser checks at
computer and phone size): seating, reordering, "🎱 A Pool", no-show, the
double-tap guard and the closed-bar guard all work. Three problems remain
before the bar uses the list again:

1. **Second tab from the floor map (money risk).** A group waits at a regular
   table with an open tab. Staff tap a free pool table on the floor map and
   pick that group in "Desde lista de espera". The POS opens a **new** tab on
   the pool table. The first tab stays open on the regular table, which stays
   "en uso", and its products can go unpaid. The list's own "🎱 A Pool"
   button does this correctly (it moves the same tab).
2. **English labels on the Spanish screen:** "WAITING LIST", "N waiting",
   "+ Add", "e.g. López, Mesa 4...". The panel's texts are not in the
   translation files.
3. **No automated test** covers the waiting list, which is how the April
   bugs reached the bar.

## What changes

### 1. Opening a table for a group that already has a tab (high-risk: ticket open)

In `POST /tickets` with `waiting_list_entry_id`:

- If the group is **seated with an open tab** (status SEATED, its floor
  ticket OPEN), the POS **moves that tab** to the chosen table instead of
  opening a new one — exactly what "🎱 A Pool" / "Asignar" in the list do
  today: the old table is freed, a pool timer starts if the new table is a
  pool table, products and the customer name stay on the tab.
  - Chosen table is a pool table → the group leaves the list (ASSIGNED).
  - Chosen table is a regular table or bar seat → the group stays in the
    list as SEATED at the new table (same as the list's "Asignar").
  - The answer is the moved tab, so the screen opens it as today.
- If the group is **waiting without a tab** (WAITING), or its old tab is no
  longer open: unchanged (a new tab opens and the group leaves the list).
- All existing refusals stay: closed bar, table in use, table still holding
  an open tab.
- The move is all-or-nothing: if anything fails, nothing changes.

### 2. Labels in Spanish (and English)

Every visible text of the waiting-list panel and of the floor map's
"Desde lista de espera" picker moves to `es.ts` / `en.ts`. Spanish wording:
"Lista de espera", "{{count}} esperando", "+ Agregar",
"ej. López, Mesa 4…"; texts that are already Spanish keep their wording.

### 3. Tests

A backend CI test (plain script, `python -m tests.test_waiting_list`, added
to `ci_suite.txt`) that runs the checks from 2026-12-08 on a fresh database:
order and manual reorder, seat at a regular table, move to pool (one tab, one
timer, old table free), busy table refused, no-show with an empty tab, no-show
refused with products, leave the list but keep the tab, a tab cannot join
twice, closed bar refused, and the floor-map case above (one tab, old table
free) for a pool table and for a regular table.

## Non-goals

- No TV screen, customer QR, notifications or wait statistics (decide after
  a weekend trial).
- No change to which tables the list's "Asignar" window offers.
- The mobile app is not touched.

## Approaches

- **A. Move the existing tab (chosen).** Same behaviour as the list's own
  buttons; staff can't create a second tab by picking the "wrong" path.
- B. Refuse with a message ("this group already has a tab at T03; use
  🎱 A Pool"). Safe, but makes staff redo the action.
- C. Hide seated groups from the floor-map picker. Hides the problem from
  the screen but leaves the API open to it.
