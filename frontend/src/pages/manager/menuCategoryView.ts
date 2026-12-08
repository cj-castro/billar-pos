// Rules for the Gestión del Menú page: which categories show (category buttons
// and search) and which are open. No React and no imports, so the plain check
// script (frontend/tests/menuCategoryView.check.ts) can run it directly in Node.

export const OPEN_CATEGORIES_KEY = 'menuMgmt.openCategories.v1'

/** The stored list of open category ids. Anything unreadable means "all closed". */
export function parseOpenCategories(raw: string | null): Set<string> {
  if (!raw) return new Set()
  try {
    const value: unknown = JSON.parse(raw)
    if (Array.isArray(value) && value.every(x => typeof x === 'string')) return new Set(value)
  } catch {
    // not JSON: fall through
  }
  return new Set()
}

function defaultStorage(): Storage | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage : null
  } catch {
    return null
  }
}

/** Never throws (private mode, blocked storage). */
export function loadOpenCategories(storage: Pick<Storage, 'getItem'> | null = defaultStorage()): Set<string> {
  try {
    return parseOpenCategories(storage ? storage.getItem(OPEN_CATEGORIES_KEY) : null)
  } catch {
    return new Set()
  }
}

/** Never throws (private mode, full storage). */
export function saveOpenCategories(ids: Set<string>, storage: Pick<Storage, 'setItem'> | null = defaultStorage()): void {
  try {
    storage?.setItem(OPEN_CATEGORIES_KEY, JSON.stringify([...ids]))
  } catch {
    // the page still works; it just won't remember
  }
}

export interface CategoryView<C, I> {
  category: C
  items: I[]
  open: boolean
}

export function buildCategoryView<C extends { id: string }, I extends { category_id: string; name: string }>(
  categories: C[],
  items: I[],
  opts: { query: string; selectedId: string | null; openIds: Set<string> },
): { rows: CategoryView<C, I>[]; selectedId: string | null; noMatchInSelected: boolean } {
  const selectedId = opts.selectedId && categories.some(c => c.id === opts.selectedId) ? opts.selectedId : null
  const q = opts.query.toLowerCase().trim()
  const rows: CategoryView<C, I>[] = []
  for (const category of categories) {
    if (selectedId && category.id !== selectedId) continue
    const catItems = items.filter(i => i.category_id === category.id && (!q || i.name.toLowerCase().includes(q)))
    if (q && catItems.length === 0) continue
    rows.push({
      category,
      items: catItems,
      // A search shows every match open. Otherwise the stored state decides; the page
      // adds a category to it when its button is tapped, so its title can still close it.
      open: q !== '' || opts.openIds.has(category.id),
    })
  }
  return { rows, selectedId, noMatchInSelected: selectedId !== null && q !== '' && rows.length === 0 }
}
