# Waiting List Order Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep the manager's order when a group leaves the list from the ticket side (close, cancel, force-close, ghost cleanup, transfer), and keep a group that already got its pool table out of the list when its tab moves.

**Architecture:** `tickets.py` calls `waiting_list._reorder_positions()` (imported inside the function, as in `open_ticket`) instead of its own arrival-time renumbering, and after the transfer sync; the transfer sync only follows WAITING/SEATED entries.

**Tech Stack:** Flask + SQLAlchemy + PostgreSQL; plain-script test.

**Spec:** `docs/superpowers/specs/2026-12-08-waiting-list-order-addendum-design.md`

## Global Constraints

- High-risk: ticket close and transfer. Only the waiting-list renumbering and the transfer sync's status filter change; nothing about payment, charges or cancel rules.
- Renumbering = `_reorder_positions()` (current position order, 1..N).
- An ASSIGNED entry never changes on transfer; re-joining uses the existing `POST /waiting-list` with `floor_ticket_id` (any role), landing at the end.

## Review Focus

1. Two entries linked to one ticket (old ASSIGNED + new SEATED after re-joining): transfer and close must act on the active one only. Pinned in the test.
2. Close/cancel of a ticket whose group is NOT in the list: list untouched. Pinned in the test.
3. Ghost cleanup closing several tickets at once: order kept. Covered by the same helper; not separately tested (needs ghost setup) — reviewer checks.
4. Socket event after close/transfer still `waiting:update` (unchanged callers). Reviewer checks.

---

### Task 1: One renumbering rule on the ticket side

**Files:** Modify `backend/app/api/tickets.py` (`_close_linked_waiting_entry`, `transfer_ticket` waiting-list sync); Modify `backend/tests/test_waiting_list.py`.

- [ ] **Step 1: Add checks** to `test_waiting_list.py`: manager order kept after a queued group's tab is cancelled, paid (`close` with `payment_type: CASH`) and force-closed; ticket-screen transfer of a SEATED group to pool → leaves, rest 1..N, no gap; to another regular table → same place, new table; a group that got its pool table, transferred to a regular table → stays out (entry ASSIGNED, not in list); re-join from its tab as a waiter → SEATED, last; transfer/close then act on the new entry; closing a tab whose group is not in the list leaves the list unchanged.
- [ ] **Step 2: Run on a scratch DB.** Expected: order/gap/stay-out checks FAIL.
- [ ] **Step 3: Implement:** in `_close_linked_waiting_entry` replace the created_at renumbering with `_reorder_positions()`; in `transfer_ticket` filter the sync lookup to `('WAITING', 'SEATED')` and call `_reorder_positions()` after the status change.
- [ ] **Step 4: Run the test, then the full CI suite.** Expected: all PASS.
- [ ] **Step 5: Commit** spec, plan, test, `tickets.py`.
