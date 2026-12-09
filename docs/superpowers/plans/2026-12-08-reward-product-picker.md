# Reward Product Picker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the 8-row multi-select "Productos" box in the frequenteasy reward link form with a search box, a list grouped by category with checkboxes, and an "Elegidos (N)" line of removable tags.

**Architecture:** The filter/group/sort rules go in a small pure module (`rewardProductPicker.ts`) with a Node check script, the same pattern as `menuCategoryView.ts`. `LoyaltySettings.tsx` only renders what the module returns. No backend change.

**Tech Stack:** React + TypeScript (Vite), TanStack Query, Tailwind; Node 25 type stripping for the check script; Playwright (scratchpad) for the browser check.

**Spec:** `docs/superpowers/specs/2026-12-08-reward-product-picker-design.md`

## Global Constraints

- Only the "Productos" picker in `frontend/src/components/LoyaltySettings.tsx` changes. The "Categoría" picker, the request body (`item_ids`), the backend and `mobile/` stay the same.
- Search ignores upper/lower case and accents ("limon" finds "Limón").
- Categories in the order `/menu/categories` returns them (the Gestión del Menú order); products A–Z inside a category.
- A checkbox tap adds or removes only that product; it never clears other picks.
- Chosen products stay chosen when the search hides them.
- Inactive products show, greyed and marked "inactivo".
- No match: "Ningún producto coincide con «…»."
- Every new string goes in both `frontend/src/i18n/es.ts` and `en.ts` (Spanish first).
- Public repo: no prices, costs or other business numbers in tests or docs.

## Review Focus

1. A saved link whose product no longer exists in the menu list: its tag must still show (label "producto ya no existe") so the owner can remove it, and saving must not crash. Pinned in Task 1 (`chosenTags`) check.
2. A product whose `category_id` is not in the category list: it must still appear, in a last group "Sin categoría". Pinned in Task 1 check.
3. Search with spaces only, or surrounding spaces ("  tecate "): treated as trimmed; spaces only = no filter. Pinned in Task 1 check.
4. Opening "Editar" on an already linked reward: its saved products start ticked and show as tags. Pinned in Task 2 browser check.
5. Long names / phone width: tags wrap onto several lines; the list scrolls inside its own box, the Guardar button stays reachable. Pinned in Task 2 browser check (phone viewport).

---

### Task 1: Picker rules module

**Files:**
- Create: `frontend/src/components/rewardProductPicker.ts`
- Test: `frontend/tests/rewardProductPicker.check.ts`

**Interfaces:**
- Produces:
  - `foldForSearch(s: string): string` — NFD, strip `̀-ͯ`, lower case, trim.
  - `interface PickerProduct { id: string; name: string; category_id: string | null; is_active: boolean }`
  - `interface PickerGroup { id: string | null; name: string | null; items: PickerProduct[] }` — `id/name` null = "Sin categoría" group (the component supplies the translated label).
  - `groupProducts(categories: {id: string; name: string}[], items: PickerProduct[], query: string): PickerGroup[]` — keeps category order as given, drops empty groups, sorts items with `a.name.localeCompare(b.name, 'es', { sensitivity: 'base' })`, filters by `foldForSearch(item.name).includes(foldForSearch(query))` when the folded query is not empty; orphan items go to one last group with `id: null`.
  - `chosenTags(ids: string[], items: PickerProduct[]): { id: string; name: string | null; is_active: boolean }[]` — same order as `ids`; `name: null` when the id is not in `items`.
  - `toggleId(ids: string[], id: string): string[]` — removes if present, appends if absent; never returns the same array instance.

- [ ] **Step 1: Write the failing check script** (style of `frontend/tests/menuCategoryView.check.ts`: `check(label, cond, detail)`, PASS/FAIL lines, exit 1 on any failure). Fixtures: categories `[{id:'A',name:'Cervezas'},{id:'B',name:'Comida'}]` in that order; items `Victoria`(A), `corona`(A), `Limón Shot`(B, inactive), `Hotdog`(B), `Huérfano`(category `'Z'`). Checks:
  - `foldForSearch('  Limón ')` = `'limon'`.
  - empty query: groups `['A','B',null]` in that order; A items `['corona','Victoria']` (case-insensitive A–Z); B items `['Hotdog','Limón Shot']`.
  - query `'limon'` → one group B with `Limón Shot` only; inactive item kept with `is_active: false`.
  - query `'  VICTORIA '` → one group A with `Victoria`.
  - query `'   '` → same as empty query.
  - query `'zzz'` → `[]`.
  - `chosenTags(['4','gone'], items)` → `[{id:'4',name:'Hotdog',...},{id:'gone',name:null,...}]`.
  - `toggleId(['1'],'2')` → `['1','2']`; `toggleId(['1','2'],'1')` → `['2']`; input array unchanged.

- [ ] **Step 2: Run it to see it fail**

Run: `node frontend/tests/rewardProductPicker.check.ts`
Expected: error, module `rewardProductPicker.ts` not found.

- [ ] **Step 3: Implement the module** with the signatures above.

- [ ] **Step 4: Run the check and the build**

Run: `node frontend/tests/rewardProductPicker.check.ts && (cd frontend && npm run build)`
Expected: all PASS, `0 failed`; build succeeds.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/rewardProductPicker.ts frontend/tests/rewardProductPicker.check.ts docs/superpowers
git commit -m "Reward picker: search, group and sort rules with check script"
```

### Task 2: Wire the picker into the reward link form

**Files:**
- Modify: `frontend/src/components/LoyaltySettings.tsx` (the `target === 'items'` branch, ~line 171-176, plus one `useState` for the query)
- Modify: `frontend/src/i18n/es.ts`, `frontend/src/i18n/en.ts` (block `loyalty`)
- Test: browser check `reward-picker-check.js` in the session scratchpad `pw/` folder (not committed; it logs in to a test copy)

**Interfaces:**
- Consumes: `groupProducts`, `chosenTags`, `toggleId`, `PickerProduct` from Task 1.

New strings (block `loyalty`):

| key | es | en |
|---|---|---|
| `searchProducts` | `Buscar producto…` | `Search product…` |
| `chosen` | `Elegidos ({{count}})` | `Chosen ({{count}})` |
| `inactive` | `inactivo` | `inactive` |
| `noProductMatch` | `Ningún producto coincide con «{{q}}».` | `No product matches “{{q}}”.` |
| `removeProduct` | `Quitar {{name}}` | `Remove {{name}}` |
| `noCategory` | `Sin categoría` | `No category` |
| `missingProduct` | `producto ya no existe` | `product no longer exists` |

Layout, top to bottom: "Elegidos (N)" line with tags (`flex flex-wrap`, each tag a button with `aria-label={t('loyalty.removeProduct',{name})}` and ✕; hidden when N = 0); the search input (`placeholder={t('loyalty.searchProducts')}`); a scroll box `max-h-72 overflow-y-auto` with one small category heading per group and one `<label><input type="checkbox">name</label>` per product, inactive rows `opacity-50` plus the "inactivo" word; the no-match line when `groupProducts` returns `[]` and the query is not blank. The search query is not saved and resets when the form closes.

- [ ] **Step 1: Write the browser check (fails on today's code).** Test copy: compose project `billar-rp` on port 8098 from this worktree, started with only `postgres backend frontend` (never `telegram-bot` or `backup`). In its database set `loyalty.enabled=true`, `loyalty.base_url` to an unreachable local address, no real key, and seed `loyalty.rewards_cache` with one fake unlinked reward, so nothing reaches the real frequenteasy. Log in as an owner. Steps and checks, run at desktop 1280×800 and iPhone 13:
  1. Open Ligar → Producto → Productos: a search box and category headings show; no `select[multiple]`.
  2. Type `tecate` (any accent/case variant of a seeded beer): only matching rows show.
  3. Tick it, clear the search, search a product in another category and tick it: "Elegidos (2)" shows both tags.
  4. Type `zzz`: the no-match line shows; "Elegidos (2)" still shows.
  5. Remove one tag with ✕: "Elegidos (1)"; its checkbox is unticked.
  6. Guardar → reopen with Editar: the saved product is ticked and shown as a tag (Review Focus 4).
  7. Phone: the Guardar button can be scrolled into view and clicked; tags wrap (Review Focus 5).
  8. No page errors.

- [ ] **Step 2: Run it against the test copy built from the Task 1 commit**

Expected: step 1 FAILS (the old `select[multiple]` is there).

- [ ] **Step 3: Add the strings to `es.ts` and `en.ts`, then replace the `<select multiple>` branch** as laid out above, using the Task 1 functions. Keep `itemIds`/`setItemIds` and the submit body unchanged.

- [ ] **Step 4: Rebuild the test copy's frontend and run the checks**

Run: `node frontend/tests/rewardProductPicker.check.ts && (cd frontend && npm run build)`, then the browser check.
Expected: all PASS, both viewports.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/LoyaltySettings.tsx frontend/src/i18n/es.ts frontend/src/i18n/en.ts
git commit -m "Reward link form: product search, grouped checklist and chosen tags"
```
