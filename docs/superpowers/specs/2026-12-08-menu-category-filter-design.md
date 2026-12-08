# Gestión del Menú: category buttons and categories that open and close — design

Status: approved by CJ, 2026-12-08. Small change (short design).

## Why

The manager page **Gestión del Menú** shows every category one after another, each as a full table.
With 13 categories and about 90 dishes, finding one dish means a long scroll, on a computer and
even more on a phone. CJ wants to get to a category fast and keep the page short.

## Goals

1. **Category buttons under the search bar.** One button for **Todas** and one per category, with
   its item count (the same number as the category title shows today).
   - Tapping a category button shows **only that category**, opened. The others are hidden.
   - The button stays highlighted while it is selected. Tapping **Todas** shows all categories again.
   - (CJ picked this, option A, over "scroll to the category and keep the others on the page".)
2. **Each category title opens and closes its table.** The title row works as a button, with ▸ when
   closed and ▾ when open. The badge (BAR / KITCHEN) and the item count stay on the title row.

## Decided (Claude's calls, approved by CJ)

- **Start closed.** On the first visit every category is closed, so the page opens as a short list of
  titles. The browser remembers which categories were left open (per browser, in `localStorage`),
  so the page opens the way the manager left it.
- **Search.** While the search box has text, every category with a match is shown **open** and
  categories with no match are hidden, as today. This does not change the remembered open/closed
  state. Clearing the search puts the page back as it was.
- **Search and a selected category together.** The search looks only inside the selected category.
  If nothing matches there, the page says so (no silent empty page).
- **Selected category is not remembered.** Opening the page always starts on **Todas**.
- **A selected category opens** even if it was closed. Its title can still close it.
- **Empty categories** (no dishes) still get a button and a title, as today.
- **Phone.** Buttons wrap onto more lines on a wide screen and scroll sideways in one row on a phone.
  The search and the buttons stay reachable at the top while scrolling (inside the existing sticky header).
- **Text.** New words ("Todas", and labels for opening and closing a category) go in both
  `es.ts` and `en.ts`; Spanish first.

## Non-goals

- The **order screen** (adding a dish to a ticket) does not change.
- No new filters by status, price, recipe or routing. Only the category buttons and the search.
- No change to what the tables show, to editing, to the 📦 recipe window, or to the "Categorías" window.
- No server, database or migration change.

## Anti-goals (a failure even if it "works")

- A dish that exists but cannot be found: a hidden category with no way to see it, or the search
  missing a dish because its category is closed or not selected without saying so.
- Editing broken: an open edit row or the recipe window losing what was typed because a category
  closed or the selection changed.
- The page worse on a phone than today (buttons pushing the list off the screen).

## Approaches

1. **Show only the selected category** — *picked by CJ.* Fastest to find a dish; pairs with search.
2. **Scroll to the category and open it, keep the others** — keeps the full view, but a phone still
   scrolls a lot.
3. A side list of categories — rejected: does not fit a phone screen.

## Constraints

- Frontend only: `frontend/src/pages/manager/MenuManagementPage.tsx` (and small new pieces if the
  builder wants to split them out), plus `es.ts` / `en.ts`.
- The frontend has no automatic test setup. Check: `npm run build` passes, plus a scripted browser
  run on a test copy at a computer size and a phone size covering the goals above.

## Left to the builder

- Exact look of the buttons (follow the page's existing slate/sky style).
- The `localStorage` key name; a stored value that cannot be read is ignored (all closed).
- Whether to add "abrir todo / cerrar todo" — not required.
