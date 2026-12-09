/**
 * Rules of the "Productos" picker in the frequenteasy reward link form:
 * search (case and accent blind), grouping by category, A-Z order, chosen tags.
 * Pure functions, checked by frontend/tests/rewardProductPicker.check.ts.
 */

export interface PickerProduct {
  id: string
  name: string
  category_id: string | null
  is_active: boolean
}

/** id/name null = products whose category is not in the list ("Sin categoría"). */
export interface PickerGroup {
  id: string | null
  name: string | null
  items: PickerProduct[]
}

export interface ChosenTag {
  id: string
  /** null when the product is no longer in the menu list. */
  name: string | null
  is_active: boolean
}

export function foldForSearch(s: string): string {
  return s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().trim()
}

const byName = (a: PickerProduct, b: PickerProduct) => a.name.localeCompare(b.name, 'es', { sensitivity: 'base' })

export function groupProducts(
  categories: { id: string; name: string }[],
  items: PickerProduct[],
  query: string,
): PickerGroup[] {
  const q = foldForSearch(query)
  const shown = q ? items.filter(i => foldForSearch(i.name).includes(q)) : items
  const known = new Set(categories.map(c => c.id))
  const groups: PickerGroup[] = categories.map(c => ({
    id: c.id,
    name: c.name,
    items: shown.filter(i => i.category_id === c.id).sort(byName),
  }))
  groups.push({ id: null, name: null, items: shown.filter(i => !i.category_id || !known.has(i.category_id)).sort(byName) })
  return groups.filter(g => g.items.length > 0)
}

export function chosenTags(ids: string[], items: PickerProduct[]): ChosenTag[] {
  const byId = new Map(items.map(i => [i.id, i]))
  return ids.map(id => {
    const it = byId.get(id)
    return { id, name: it ? it.name : null, is_active: it ? it.is_active !== false : true }
  })
}

export function toggleId(ids: string[], id: string): string[] {
  return ids.includes(id) ? ids.filter(x => x !== id) : [...ids, id]
}
