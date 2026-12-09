# Waiting List Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop the floor map from opening a second tab for a waiting-list group that already has one, put the waiting-list texts in the translation files, and cover the waiting list with a CI test.

**Architecture:** `POST /tickets` with `waiting_list_entry_id` reuses the waiting list's own `_relocate_ticket` (imported inside the function: `waiting_list.py` already imports `tickets.py` at module level). The panel and floor-map picker read their texts from `es.ts`/`en.ts`. A plain-script backend test joins `ci_suite.txt`.

**Tech Stack:** Flask + SQLAlchemy + PostgreSQL; React + TypeScript + react-i18next; plain-script tests; Playwright (scratchpad) for the browser check.

**Spec:** `docs/superpowers/specs/2026-12-08-waiting-list-fixes-design.md`

## Global Constraints

- High-risk area (ticket open): call it out in the PR; do not weaken an existing test.
- A SEATED group with an OPEN floor ticket → move that ticket (same as "🎱 A Pool"/"Asignar"); pool target → ASSIGNED, other target → SEATED at the new table; response = the moved ticket.
- WAITING group, or old tab not open → unchanged (new ticket, group leaves the list).
- All existing refusals stay (BAR_CLOSED, RESOURCE_OCCUPIED, table still holding an open tab). All-or-nothing.
- Spanish wording: "Lista de espera", "{{count}} esperando", "+ Agregar", "ej. López, Mesa 4…"; texts already in Spanish keep their wording; every string in both `es.ts` and `en.ts`.
- `mobile/` untouched. Public repo: no business numbers in tests.

## Review Focus

1. Floor map → regular table for a SEATED group: the group must stay in the list at the new table, old table freed, no pool timer. Pinned in Task 1 test.
2. The SEATED group's tab has products and a running pool timer (it was moved to pool earlier and is now going back to a floor table via the picker is not possible — picker only offers free tables): moving keeps products; timer stopped and charged. Pinned in Task 1 test (products kept).
3. Floor map → the table the group is already on: refused as occupied (it is IN_USE), nothing changes. Pinned in Task 1 test.
4. Stale entry: SEATED but the floor ticket was paid/closed meanwhile → behaves like WAITING (new tab), no crash. Pinned in Task 1 test.
5. The response is the moved tab; the floor map navigates to `/ticket/<id>` of the old tab, which must be the same id. Pinned in Task 1 test.

---

### Task 1: Floor map moves an existing tab; waiting-list CI test

**Files:**
- Modify: `backend/app/api/tickets.py` (`open_ticket`, before the new-ticket block)
- Create: `backend/tests/test_waiting_list.py`
- Modify: `backend/tests/ci_suite.txt` (add `test_waiting_list`)

**Interfaces:**
- Consumes: `app.api.waiting_list._relocate_ticket(entry, ticket, target, user_id) -> Ticket`, `_reorder_positions()`, `_emit_waiting_update()`.

- [ ] **Step 1: Write the test** in the style of `tests/test_requested_bill_table.py` (scratch-DB guard, `check()`, test client, own tables with a tag, cash session opened if none). Checks (flask test client, ADMIN token for moves, a WAITER token for the rest):
  - add 3 → positions 1,2,3; manager move up twice; cancel one → manual order kept, renumbered; waiter move → 403; bad direction → 400
  - floor resource without ticket → 422 `TICKET_REQUIRED`
  - assign to regular table → SEATED, one open tab, table IN_USE; assign to pool → same tab id on pool, regular table AVAILABLE, one running timer, ASSIGNED
  - assign to busy pool → 409, still WAITING, no tab
  - no-show seated with empty tab → tab CANCELLED, table AVAILABLE; with a product on the tab → 422, tab kept (skip with a PASS-less note if no product can be added)
  - dequeue → leaves list, tab open; same tab joins twice → 409 `TICKET_ALREADY_QUEUED`
  - closed bar (temporarily close the session) → assign 403 `BAR_CLOSED`, nothing changes
  - **floor map, pool:** SEATED group with a product on its tab; `POST /tickets {resource_id: pool, waiting_list_entry_id}` → 200/201 with the **same ticket id**; exactly one open tab for that name; product still on it; old table AVAILABLE; pool IN_USE with one running timer; entry ASSIGNED
  - **floor map, regular table:** SEATED group; `POST /tickets` to another regular table → same ticket id, entry SEATED with `floor_resource_id` = new table, old table AVAILABLE, no timer
  - **floor map, own table:** POST to the table the group is on → 409, nothing changes
  - **stale entry:** SEATED group whose tab was closed → POST creates a new ticket, entry ASSIGNED, no error

- [ ] **Step 2: Run it** on a scratch DB (init-db + seed + migrations). Expected: the four floor-map checks FAIL (second ticket); all others PASS.

- [ ] **Step 3: Implement in `open_ticket`:** after the resource checks and before creating a ticket, if `waiting_list_entry_id` names an entry with status SEATED whose `floor_ticket_id` is an OPEN ticket: lock entry and ticket, `_relocate_ticket(...)`, `_reorder_positions()`, audit `WAITLIST_ASSIGN`, commit (rollback on `SQLAlchemyError` → 500 `ASSIGN_FAILED`), emit `waiting_list:update` and the floor update, return the moved ticket with 200. Import the helpers inside the function.

- [ ] **Step 4: Run the test**, then the whole CI suite. Expected: all PASS.

- [ ] **Step 5: Commit** spec, plan, test, suite line, `tickets.py`.

### Task 2: Waiting-list texts in the translation files

**Files:**
- Modify: `frontend/src/components/WaitingListPanel.tsx`, `frontend/src/pages/FloorMapPage.tsx` (only the "Desde lista de espera" picker and its labels)
- Modify: `frontend/src/i18n/es.ts`, `frontend/src/i18n/en.ts` (extend block `waitingList`)

- [ ] **Step 1: Browser check first** (scratchpad `pw/wl-panel-check.js` adapted): expects "Lista de espera", "2 esperando", "+ Agregar", placeholder "ej. López, Mesa 4…", and in English mode "Waiting list"/"+ Add"; plus the existing flow checks. Run against a test copy of Task 1's commit. Expected: label checks FAIL.

- [ ] **Step 2: Move every visible string** of the panel and of the picker into `waitingList.*` keys (es + en); English strings translated, Spanish wording kept. Use `useTranslation`.

- [ ] **Step 3: Build and rerun** the browser check (desktop + iPhone 13). Expected: all PASS, no page errors.

- [ ] **Step 4: Commit.**
