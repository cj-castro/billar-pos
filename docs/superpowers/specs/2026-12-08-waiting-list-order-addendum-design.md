# Waiting list order: keep the manager's order when a tab closes or moves

Status: approved by CJ 2026-12-08 (item 3: stay out; staff can put the group back at the end).
Addition to `2026-12-08-waiting-list-fixes-design.md` (same branch, same PR).

## Why

A manager can reorder the waiting list with ↑/↓. Every way a group leaves
the list from the list itself keeps that order and renumbers the rest 1..N.
Two ways a group leaves the list from the **ticket** side do not:

1. **Closing a tab resets the order.** When the tab of a group that is still
   in the list ends, the list is renumbered by **arrival time**, which throws
   away the manager's order. This happens on all four ways a tab ends: paying
   (close), cancelling, force-closing, and the cleanup of abandoned tickets.
   It is the April symptom "reordering never works", on a path the
   November fix did not touch. Staff will see it on the first busy night.
2. **Moving a tab from the ticket screen leaves a gap.** When a seated group's
   tab is moved to a pool table with the ticket screen's "Transferir", the
   group leaves the list but the others are not renumbered (1, 2, 4).

While checking (2), one more case showed up:

3. **A group that already got its pool table can rejoin the list.** If its tab
   is later moved from the pool table to a regular table or bar seat (for
   example to keep drinking after playing), the group goes back into the
   waiting list as "seated, waiting for pool", with its old number.

## What changes (high-risk: ticket close and transfer)

- **(1)** When a tab ends, its group leaves the list as today (status
  ASSIGNED after paying/force-close/cleanup, CANCELLED after cancel), and the
  remaining groups keep their current order, renumbered 1..N — the same rule
  the list's own buttons use. Nothing else in closing a tab changes.
- **(2)** After a ticket-screen move, the list is renumbered the same way:
  - seated group moved to a pool table → leaves the list, rest renumbered;
  - seated group moved to another regular table or bar seat → stays in the
    list at the same place, now shown at the new table.
- **(3) Decided by CJ: stay out.** A group that already got its pool table
  stays out of the list when its tab is moved to a regular table or bar
  seat; only groups still in the list (waiting or seated) follow their tab.
  Waiter, manager and owner can put it back **at the end of the line** with
  the ticket screen's existing "⏳ unirse a la lista de espera" button (shown
  on regular-table tickets whose group is not in the list); no new button.

## Tests

Added to `backend/tests/test_waiting_list.py` (already in CI):
- manager order Carla, Ana, Beto; Ana's tab is cancelled → Carla, Beto
  (not arrival order); same with a tab that is paid (close) and force-closed;
- seated group moved to pool from the ticket screen → leaves, rest 1..N;
- seated group moved to another regular table → same place, new table;
- (3) a group that got its pool table, moved to a regular table → stays out
  of the list; joining again from its tab (as a waiter) → SEATED at the end;
  that new entry then follows its tab and leaves when the tab is paid.

## Non-goals

No change to how a tab is paid, charged or cancelled; no change to the
waiting-list screen; mobile app untouched.

## Approaches

- **A. One renumbering rule everywhere (chosen).** The ticket side calls the
  same "renumber keeping order" the list uses. Small, and the list can no
  longer disagree with itself.
- B. Renumber only when the list is read. Hides gaps on screen but leaves
  the stored order wrong for every other reader (mobile app, history).
