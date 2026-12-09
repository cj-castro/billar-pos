# Reward product picker: search and grouped list

Status: approved by CJ 2026-12-08.

## Why

When the owner links a frequenteasy reward to products (Configuración →
Lealtad → Ligar → Producto → Productos), the products show in a small
8-row multi-select box. The box holds every dish, but in a jumbled order:
most dishes share the same sort number, so the database returns them in no
useful order. The owner cannot find products and thinks some are missing.
A multi-select box also loses the earlier picks when the owner clicks
without holding Ctrl/Cmd.

## What changes

Only the "Productos" picker inside the reward link form
(`frontend/src/components/LoyaltySettings.tsx`). The "Categoría" picker,
the saved data and the backend stay the same.

1. **Search box** above the list ("Buscar producto…"). Typing filters the
   list by product name, ignoring upper/lower case and accents
   ("limon" finds "Limón").
2. **Grouped list.** Products show under their category name, in the same
   category order as Gestión del Menú. Inside a category, products are in
   alphabetical order. The list area is taller than today and scrolls.
3. **Checkboxes.** Each product has a checkbox. A tap adds or removes that
   one product; it never clears the other picks.
4. **Chosen products stay visible.** Above the search box, a line shows
   "Elegidos (N)" with each chosen product as a small tag with ✕ to remove
   it. Picks stay chosen when the search hides them.
5. **Inactive products** still show (a reward may need them), greyed and
   marked "inactivo".
6. **No match:** "Ningún producto coincide con «…»."
7. All new text in `es.ts` and `en.ts`.

## Non-goals

- No change to how rewards are applied on a ticket.
- No change to the menu API or its order.
- The mobile app is not touched.

## Approaches

- **A. Search + grouped checkbox list (chosen).** Fixes finding, order and
  lost picks in one place; small change in one component.
- B. Only sort the existing box by name. Cheapest, but still no search and
  the Ctrl/Cmd problem stays.
- C. Fix the order in the API for every screen. Wider change that touches
  other screens; not needed for this problem.

## Test

A Node check script for the pure filter/group function (accents, case,
category order, alphabetical order, inactive marking, empty result), plus
a browser check on a test copy: search, tick two products in different
categories, clear the search, both stay chosen, save, reopen, both still
ticked.
