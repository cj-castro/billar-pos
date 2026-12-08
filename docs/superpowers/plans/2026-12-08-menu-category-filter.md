# Gestión del Menú: category buttons and collapsible categories — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On the manager page Gestión del Menú, add category buttons under the search bar (show only one category) and make each category title open and close its table.

**Architecture:** The rules (which categories show, which are open, what is remembered) live in one small pure module with no React, checked by a plain Node script. The page only wires that module to state and draws the buttons and titles.

**Tech Stack:** React + TypeScript + Tailwind (Vite), react-i18next. Node 25 runs the check script directly (built-in type stripping, no new packages).

**Spec:** `docs/superpowers/specs/2026-12-08-menu-category-filter-design.md`

## Global Constraints

- Frontend only. No server, database, migration or order-screen (`AddItemModal`) change.
- No new npm packages.
- New text in both `frontend/src/i18n/es.ts` and `en.ts`, under a new `menuFilter` block. Spanish first. Exact strings:
  - `all`: "Todas" / "All"
  - `open`: "Abrir {{name}}" / "Open {{name}}" (accessible label of a closed title)
  - `close`: "Cerrar {{name}}" / "Close {{name}}" (accessible label of an open title)
  - `noMatchIn`: "Nada coincide con \"{{q}}\" en {{name}}." / "Nothing matches \"{{q}}\" in {{name}}."
- `localStorage` key: `menuMgmt.openCategories.v1`, value a JSON array of category ids. Anything unreadable → treated as empty (all closed). Reading or writing must never throw (private mode, quota).
- First visit: all categories closed. The selected category is never stored; the page always opens on **Todas**.
- Buttons: one row that scrolls sideways on a phone (`< sm`), wrapping on wider screens; inside the existing sticky header, below the search box.
- Style: existing slate/sky look; selected button `bg-sky-600`, others `bg-slate-700`.
- Checks before the PR: `node frontend/tests/menuCategoryView.check.ts` passes; `cd frontend && npm ci && npm run build` passes; the browser check in Task 2 passes at 1280×800 and 390×844.

## Review Focus

1. Selected category is deleted or renamed in the "Categorías" window while selected → page falls back to Todas, never an empty page. (Task 1 check `stale selection`.)
2. Search text with a selected category that has no match → the page shows `noMatchIn`, not a blank area. (Task 1 check `no match in selected`; Task 2 browser step.)
3. Editing a row (Editar) and then closing that category or switching buttons → the edit is not lost when it comes back (edit state lives in the page, not in the table). (Task 2 browser step.)
4. Corrupt or foreign value in `localStorage` (e.g. `"x"`, `{}`, `[1,2]`) → all closed, no crash. (Task 1 check `bad storage`.)
5. Search with mixed case and accents typed the same way as today (`toLowerCase().includes`) → same matches as today; a matching category opens even if stored closed. (Task 1 check `search opens`.)

---

### Task 1: The rules module and its check

**Files:**
- Create: `frontend/src/pages/manager/menuCategoryView.ts`
- Create: `frontend/tests/menuCategoryView.check.ts` (outside `src`, so `tsc` for the app does not include it)

**Interfaces:**
- Produces (exact):
  ```ts
  export const OPEN_CATEGORIES_KEY = 'menuMgmt.openCategories.v1'
  export function parseOpenCategories(raw: string | null): Set<string>
  export function loadOpenCategories(storage?: Pick<Storage, 'getItem'>): Set<string>      // default window.localStorage; never throws
  export function saveOpenCategories(ids: Set<string>, storage?: Pick<Storage, 'setItem'>): void // never throws
  export interface CategoryView<C, I> { category: C; items: I[]; open: boolean }
  export function buildCategoryView<C extends { id: string }, I extends { category_id: string; name: string }>(
    categories: C[], items: I[],
    opts: { query: string; selectedId: string | null; openIds: Set<string> },
  ): { rows: CategoryView<C, I>[]; selectedId: string | null; noMatchInSelected: boolean }
  ```
- Rules for `buildCategoryView` (keep categories in the given order; items in the given order):
  - `selectedId` that is not among `categories` → treated as `null` and returned as `null`.
  - With a selected category, only that category is a row.
  - `q = query.toLowerCase().trim()`; when `q` is non-empty a row keeps only items whose `name.toLowerCase()` includes `q`, and rows with no items are dropped.
  - `open` = `q !== ''` OR `category.id === selectedId` OR `openIds.has(category.id)`.
  - `noMatchInSelected` = selected category set AND `q !== ''` AND no rows.
  - With no query, empty categories still appear as rows.
- No React, no i18n and no other imports in this module (the check script imports it directly).

- [ ] **Step 1: Write the check script** `frontend/tests/menuCategoryView.check.ts`, in the repo's plain-script style: `check(label, cond)` prints `PASS`/`FAIL`, exits 1 on any failure. It imports `../src/pages/manager/menuCategoryView.ts`. Fixtures: categories A, B, C (C empty); items `Fortuna Stout`(A), `Jabali Bock`(A), `Hotdog`(B). Checks, by label:
  - `todas, closed`: no query, no selection, empty openIds → 3 rows, all `open === false`, C has 0 items.
  - `remembered open`: openIds {B} → only B open.
  - `select`: selectedId A → 1 row, A, open, 2 items.
  - `stale selection`: selectedId `'gone'` → 3 rows and returned `selectedId === null`.
  - `search opens`: query `'  STOUT '` → 1 row (A), open, 1 item, even with empty openIds.
  - `search inside selected`: selectedId B, query `bock` → 0 rows, `noMatchInSelected === true`.
  - `no match in selected` is that same case; plus selectedId A, query `bock` → 1 row, `noMatchInSelected === false`.
  - `bad storage`: `parseOpenCategories` of `null`, `'x'`, `'{}'`, `'[1,2]'` → empty Set; of `'["a","b"]'` → {a,b}.
  - `storage throws`: `loadOpenCategories` with a getItem that throws → empty Set; `saveOpenCategories` with a setItem that throws → no throw.
  - `round trip`: save {a,b} into a fake storage, then load → {a,b}; stored under `menuMgmt.openCategories.v1`.
- [ ] **Step 2: Run it, expect failure** — `node frontend/tests/menuCategoryView.check.ts` → fails (module missing).
- [ ] **Step 3: Write `menuCategoryView.ts`** to the interface and rules above. `parseOpenCategories` accepts only an array of strings.
- [ ] **Step 4: Run the check, expect all PASS**, then `cd frontend && npm run build` → passes.
- [ ] **Step 5: Commit** — `git add frontend/src/pages/manager/menuCategoryView.ts frontend/tests/menuCategoryView.check.ts && git commit -m "Menu page: rules for category buttons and open/closed categories"`

### Task 2: Wire it into Gestión del Menú, add the text, check in a browser

**Files:**
- Modify: `frontend/src/pages/manager/MenuManagementPage.tsx` (sticky header ~line 303, search box ~315, category loop ~326-345)
- Modify: `frontend/src/i18n/es.ts`, `frontend/src/i18n/en.ts` (new `menuFilter` block, strings in Global Constraints)

**Interfaces:**
- Consumes: everything Task 1 produces.
- Page state: `selectedCategoryId: string | null` (starts `null`), `openIds: Set<string>` (starts from `loadOpenCategories()`, saved with `saveOpenCategories` on every toggle). `searchQuery` stays as it is.

- [ ] **Step 1: Header.** Move the search box into the existing sticky header (below the title row) and add the button row under it: **Todas** first, then one button per category in `categories` order, label `"{name} {count}"` where count = that category's items (same list the title counts today, inactive included). Tapping a category sets `selectedCategoryId`; tapping **Todas** sets `null`. Selected button highlighted per Global Constraints. Row: `flex gap-2 overflow-x-auto sm:flex-wrap`, buttons `whitespace-nowrap shrink-0`.
- [ ] **Step 2: Titles.** Render from `buildCategoryView(...)`. The title row (name, BAR/KITCHEN badge, count) becomes one `<button>` with `aria-expanded` and the `menuFilter.open` / `menuFilter.close` label, ▸ when closed and ▾ when open; tapping toggles that id in `openIds` (a title shown open only because of search or selection toggles the stored value without hiding it while that reason lasts). The table renders only when `open`. If `noMatchInSelected`, show `menuFilter.noMatchIn` in `text-slate-400`. Leave edit/recipe/deactivate state and handlers untouched.
- [ ] **Step 3: Text.** Add the `menuFilter` block to both `es.ts` and `en.ts` with the exact strings.
- [ ] **Step 4: Build** — `cd frontend && npm run build` → passes; `node frontend/tests/menuCategoryView.check.ts` → all PASS.
- [ ] **Step 5: Browser check** on a test copy of the POS started from this worktree (its own compose project and port, a copy of local data; never the main local POS on :8080). With a scripted browser at 1280×800 and at 390×844, as a manager:
  - first load: every category closed (only titles);
  - tap a title → its table opens; reload → still open;
  - tap the "Comida" button → only Comida, open; tap **Todas** → all titles back;
  - type `fortuna` → only matching categories, open; clear → back to the previous open/closed state;
  - select a category, type something not in it → the `noMatchIn` line shows;
  - open Editar on a row, close its category, open it again → the edit row still shows what was typed;
  - at 390×844 the button row scrolls sideways and the list is still visible below it.
  Save screenshots in the scratchpad; report the results.
- [ ] **Step 6: Commit** — `git add frontend/src/pages/manager/MenuManagementPage.tsx frontend/src/i18n/es.ts frontend/src/i18n/en.ts && git commit -m "Gestión del Menú: category buttons and categories that open and close"`
