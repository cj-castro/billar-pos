# Receipt on Screen (No Printer) Implementation Plan (Part C)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An owner setting "Impresora / Pantalla" makes every "Imprimir" show the receipt on screen exactly as the 58 mm thermal printer would print it, so the POS can be demoed and used without a printer.

**Architecture:** A backend port of the print agent's receipt layout (`receipt_layout_svc.render`) feeds `GET /tickets/<id>/receipt-preview`. A test loads the real agent file and compares its ESC/POS output with `render`, line by line, so the two cannot drift. In `screen` mode the print endpoints return `{ok: true, mode: 'screen'}` without contacting the agent, chits are not sent, and the frontend opens one shared preview modal.

**Tech Stack:** Flask + SQLAlchemy + PostgreSQL; React + TypeScript + TanStack Query + zustand + Tailwind. Plain-script tests (`python -m tests.<name>`).

**Spec:** `docs/superpowers/specs/2026-12-03-ticket-lookup-cash-in-receipt-preview-design.md`, Part C (and "Calls made after the builder check" items 4-5).

## Global Constraints

- New branch `feat/receipt-preview` in a worktree off `origin/main` (Part A is a separate, unmerged branch; do not base on it). Never touch `mobile/`. Never change `scripts/print_agent/print_agent.py` (it runs by hand on the bar PC).
- CJ commits, pushes and opens PRs only on his word: stage only.
- Setting key `printing.mode`, values exactly `printer` (default) or `screen`. Owner only. Any other value: 422 `{'error': 'VALIDATION', 'message': 'Modo de impresión: "printer" o "screen"'}`.
- Receipt width 32 characters (`CHARS = 32`, 58 mm paper). The preview's text must equal the agent's `format_receipt_escpos` output line by line (text, bold, double size, alignment), including English labels, `fmt_date` format and CP850 replacement, except the venue name line.
- Header: the preview's first header line is the venue name from `venue_svc.get_venue()['name']` (the agent prints the literal `BOLA 8 POOL CLUB`); every other line, including `Pool - Food - Drinks`, matches the agent.
- In `screen` mode: `POST /tickets/<id>/print` and `POST /tickets/<id>/reprint` create no `PrintJob`, call no agent and return `{'ok': True, 'mode': 'screen'}`; reprint keeps its manager check and writes audit `RECEIPT_REPRINT_SCREEN`; `settings_svc.should_print()` returns False for every destination (no chits, no `print:failed`). In `printer` mode nothing changes.
- UI text in both `es.ts` and `en.ts`; Spanish primary. High-risk area (printing at close): the PR says so.

## Review Focus

1. A ticket with a long item name, a modifier, a promotion line and a split payment: the preview wraps and truncates exactly like the paper (Task 2 fixtures).
2. Spanish characters (ñ, á) in item names: CP850 replacement gives the same characters as paper (Task 2 fixture with `Jalapeño`).
3. `screen` mode with an item sent to the kitchen: no call to the agent, no `print:failed`, the item still reaches the KDS (Task 1 test).
4. Switching back to `printer` after `screen`: printing works as before, with a PrintJob (Task 1 test).
5. A manager tries to set `printing.mode`: 403; the owner sets `paper`: 422 (Task 1 test).

---

### Task 1: The setting and the screen-mode print paths

**Files:**
- Modify: `backend/app/services/settings_svc.py` (add `PRINT_MODE = 'printing.mode'`, `get_str(key, default) -> str`, `print_mode() -> str` returning `'screen'` or `'printer'`; `should_print` returns False when `print_mode() == 'screen'`)
- Modify: `backend/app/api/settings.py` (`_DEFAULTS['printing.mode'] = 'printer'`; validation in `put_setting` with the 422 body above, same place and style as `cash.count_by_denomination`)
- Modify: `backend/app/api/tickets.py` (`print_ticket` ~line 1912 and `reprint_ticket` ~line 1988: screen-mode short-circuit after their existing auth checks)
- Create: `backend/tests/test_receipt_preview.py` (Section 1); Modify: `backend/tests/ci_suite.txt` (append `test_receipt_preview`)

**Interfaces:**
- Produces: `settings_svc.print_mode() -> 'printer' | 'screen'`; print/reprint screen response `{'ok': True, 'mode': 'screen'}`.

- [ ] **Step 1: Write Section 1 of `backend/tests/test_receipt_preview.py` (failing)**

Scratch-DB guard, `check()`, ADMIN/MANAGER/WAITER tokens as in `backend/tests/test_ticket_lookup.py` style (copy from `test_delivery_apps.py`). Self-made fixture: a CLOSED ticket inserted by SQL; for 1.6 a menu item routed to KITCHEN as `test_delivery_apps` builds one. Save the original `printing.mode` row and restore it in `finally`.

```python
# 1.1 GET /settings/printing.mode with no row -> value 'printer'
# 1.2 manager PUT printing.mode 'screen' -> 403
# 1.3 owner PUT 'paper' -> 422 VALIDATION; owner PUT 'screen' -> 200
# 1.4 screen: POST /tickets/<id>/print as waiter -> 200 {'ok': True, 'mode': 'screen'}, PrintJob count unchanged
# 1.5 screen: POST /tickets/<id>/reprint with a manager_id -> 200 mode 'screen', no PrintJob,
#     one audit row RECEIPT_REPRINT_SCREEN; without manager_id -> 401 as today
# 1.6 screen: settings_svc.should_print('KITCHEN') and ('BAR') are False; adding a KITCHEN item and
#     sending the order leaves the item in the queue (KDS) and starts no chit thread
#     (monkeypatch tickets._spawn_auto_print_chit to record calls; assert no call)
# 1.7 owner PUT 'printer' -> should_print('KITCHEN') True again; POST /print (agent unreachable in CI)
#     creates a PrintJob as before (status not 'PRINTED'), response has no 'mode' key
```

- [ ] **Step 2: Run, see it fail**

`<runner> test_receipt_preview` — Expected: FAIL on 1.1 (value ''), 1.3, 1.4, 1.5, 1.6.

- [ ] **Step 3: Implement** as listed under Files. The short-circuit goes after the existing auth/manager check and before any `PrintJob` is created.

- [ ] **Step 4: Run, see it pass**; also `<runner> test_delivery_apps --fresh` stays green.

- [ ] **Step 5: Stage** the files above.

---

### Task 2: Receipt layout port, preview endpoint, drift test

**Files:**
- Create: `backend/app/services/receipt_layout_svc.py`
- Modify: `backend/app/api/tickets.py` (new route next to `print_ticket`)
- Modify: `backend/tests/test_receipt_preview.py` (Section 2)

**Interfaces:**
- Consumes: `_print_payload(ticket)` (`tickets.py:1900`), `venue_svc.get_venue()`.
- Produces:
  - `receipt_layout_svc.render(payload: dict, *, unpaid: bool = False, reprint: bool = False, venue_name: str = 'BOLA 8 POOL CLUB') -> list[dict]`, each line `{'text': str, 'bold': bool, 'double': bool, 'align': 'left' | 'center' | 'right'}`; `ESC d n` becomes n lines with text `''`; the cut adds nothing.
  - `GET /api/v1/tickets/<id>/receipt-preview?unpaid=true|false&reprint=true|false`, any logged-in role, `200 {'width': 32, 'lines': [...]}`, `venue_name` from the venue.

- [ ] **Step 1: Write Section 2 (failing)**

Load the agent like `backend/tests/test_modifier_promotions.py:_load_print_agent()` with `os.environ['DISABLE_LOGO'] = '1'` set before loading. Write `escpos_lines(raw: bytes) -> list[dict]`: walk the bytes; `ESC @`, `ESC t n` skip; `ESC a n` sets align (0 left, 1 center, 2 right); `ESC E n` sets bold; `ESC ! n` sets double (`n & 0x30`); `ESC d n` emits n empty lines; `GS V m n` skip; `GS v 0` raster: fail the test (logo must be off); `LF` ends a line, styled by the state when its first character was written; decode text as cp850. Fixture payloads (plain dicts, no database): cash; card with tip; split `payment_type_2`; manual discount %; a promotion line; pool time; a long item name (40+ chars) with a modifier; `Jalapeño`; pre-bill (`unpaid=True`); reprint.

```python
# 2.1 for every fixture: escpos_lines(agent.format_receipt_escpos(p, unpaid=u, reprint=r))
#     == receipt_layout_svc.render(p, unpaid=u, reprint=r)   (venue_name default)
# 2.2 render(p, venue_name='Mi Billar') differs from 2.1's lines only in the first bold+double line
# 2.3 GET /tickets/<id>/receipt-preview as waiter -> 200, width 32, first header line text == venue name,
#     and no line longer than 32
# 2.4 ?unpaid=true -> contains 'SUGERENCIA DE PROPINA'; ?reprint=true -> contains '--- REIMPRESION ---'
# 2.5 no token -> 401; unknown ticket -> 404
```

- [ ] **Step 2: Run, see it fail** (module missing / 404).
- [ ] **Step 3: Implement `render`** by porting `format_receipt_escpos` (`scripts/print_agent/print_agent.py:478-645`) and the helpers it uses (`two_col`, `center_line`, `left_line`, `wrap_lines`, `three_col`, `box_line`, `divider`, `fmt_cents`, `fmt_dur`, `fmt_date`, `applied_promotions`, `_group_line_items`, `_group_modifiers`, `enc`'s cp850 `errors='replace'` round trip) into the service, emitting styled lines instead of bytes. No logo. Then the route.
- [ ] **Step 4: Run, see it pass**.
- [ ] **Step 5: Stage**.

---

### Task 3: Frontend: preview modal, print buttons, setting

**Files:**
- Create: `frontend/src/stores/receiptPreviewStore.ts` (zustand: `{open: {ticketId, unpaid, reprint} | null, show(...), close()}`)
- Create: `frontend/src/components/ReceiptPreviewModal.tsx` (mounted once in `frontend/src/App.tsx`; fetches `/tickets/<id>/receipt-preview`; white 58 mm paper look, monospace, 32 columns, bold and double-size lines, `venueLogo()` image on top; Close button; Escape closes)
- Create: `frontend/src/utils/printResult.ts`: `handlePrintResponse(data: any, ticketId: string, opts: {unpaid?: boolean, reprint?: boolean}): boolean` opens the preview and returns true when `data?.mode === 'screen'`
- Modify the print call sites to call it and skip their "printed" toast/markPrinted when it returns true: `pages/TicketPage.tsx:288` (print) and `:309` (reprint, `reprint: true`), `pages/FloorMapPage.tsx:448` (`unpaid: true`), `pages/manager/CashSessionPage.tsx:454`, `components/PrintRetryBanner.tsx:25`
- Modify `components/PrintRetryBanner.tsx`: for failures of type RECEIPT or REPRINT that carry a `ticket_id`, add a button "Ver en pantalla" that opens the preview
- Modify `pages/manager/SettingsPage.tsx`: owner-only (`isAdmin`) block "Impresión" with a two-option choice Impresora / Pantalla writing `printing.mode` (same query/mutation pattern as `print_bar_tickets`, lines 53-60)
- Modify `frontend/src/i18n/es.ts`, `en.ts`: `receiptPreview` block — Spanish: `title: 'Vista previa del ticket'`, `close: 'Cerrar'`, `loadFailed: 'No se pudo cargar el ticket.'`, `showOnScreen: 'Ver en pantalla'`, `settingTitle: 'Impresión'`, `settingHelp: 'Sin impresora, "Imprimir" muestra el ticket en pantalla. Las comandas de cocina y barra no se imprimen.'`, `modePrinter: 'Impresora'`, `modeScreen: 'Pantalla (sin impresora)'`; English equivalents.

**Interfaces:** consumes Task 1's `{ok, mode: 'screen'}` and Task 2's `GET /receipt-preview`.

- [ ] **Step 1: Strings (both files)** · **Step 2: store, modal, helper, App mount** · **Step 3: call sites, retry banner, setting**
- [ ] **Step 4: Build** `cd frontend && npm ci && npx tsc --noEmit && npx vite build --outDir <scratch dir>` — succeeds.
- [ ] **Step 5: Stage**. (The hand check is done by CJ on a throwaway copy in Task 4.)

---

### Task 4: Full checks, hand check, PR text

- [ ] Full backend suite on a fresh empty scratch DB: `All backend CI tests passed.`
- [ ] Frontend build passes.
- [ ] Throwaway copy from the branch (own DB, own port) for CJ: set Pantalla, print a closed ticket, a pre-bill from the floor map, a reprint (PIN); switch back to Impresora.
- [ ] PR description (not opened): high-risk area (printing at close); `printing.mode`; header uses the venue name while the paper keeps the agent's header until the agent is updated; for Girish: in `screen` mode `POST /print` answers `{ok: true, mode: 'screen'}` and prints nothing (the app does not print receipts today).
