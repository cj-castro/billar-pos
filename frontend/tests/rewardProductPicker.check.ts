/**
 * Rules of the "Productos" picker in the frequenteasy reward link form.
 * Plain script (no test runner): prints PASS/FAIL, exits 1 on any failure.
 * Run:  node frontend/tests/rewardProductPicker.check.ts   (Node 22.6+ strips types)
 */
import {
  chosenTags,
  foldForSearch,
  groupProducts,
  toggleId,
  type PickerProduct,
} from '../src/components/rewardProductPicker.ts'

let passed = 0
let failed = 0
function check(label: string, cond: boolean, detail = ''): void {
  if (cond) passed++
  else failed++
  console.log(`${cond ? 'PASS' : 'FAIL'}  ${label}${detail ? `  -- ${detail}` : ''}`)
}
const eq = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)

const cats = [{ id: 'A', name: 'Cervezas' }, { id: 'B', name: 'Comida' }]
const items: PickerProduct[] = [
  { id: '1', name: 'Victoria', category_id: 'A', is_active: true },
  { id: '2', name: 'corona', category_id: 'A', is_active: true },
  { id: '3', name: 'Limón Shot', category_id: 'B', is_active: false },
  { id: '4', name: 'Hotdog', category_id: 'B', is_active: true },
  { id: '5', name: 'Huérfano', category_id: 'Z', is_active: true },
]
const shape = (groups: ReturnType<typeof groupProducts>) => groups.map(g => [g.id, g.items.map(i => i.name)])

check('foldForSearch strips accents, case and spaces', foldForSearch('  Limón ') === 'limon', foldForSearch('  Limón '))

const all = groupProducts(cats, items, '')
check('empty query: categories in given order, orphan group last',
  eq(all.map(g => g.id), ['A', 'B', null]), JSON.stringify(all.map(g => g.id)))
check('empty query: A-Z inside a category, ignoring case',
  eq(shape(all), [['A', ['corona', 'Victoria']], ['B', ['Hotdog', 'Limón Shot']], [null, ['Huérfano']]]), JSON.stringify(shape(all)))
check('group carries the category name; orphan group has null name',
  all[0].name === 'Cervezas' && all[2].name === null)

const limon = groupProducts(cats, items, 'limon')
check('"limon" finds "Limón Shot" only', eq(shape(limon), [['B', ['Limón Shot']]]), JSON.stringify(shape(limon)))
check('inactive product is kept and stays marked inactive', limon[0]?.items[0]?.is_active === false)

const vic = groupProducts(cats, items, '  VICTORIA ')
check('query is trimmed and case-insensitive', eq(shape(vic), [['A', ['Victoria']]]), JSON.stringify(shape(vic)))

check('spaces-only query = no filter', eq(shape(groupProducts(cats, items, '   ')), shape(all)))
check('orphan product is searchable', eq(shape(groupProducts(cats, items, 'huerf')), [[null, ['Huérfano']]]))
check('no match gives an empty list', eq(groupProducts(cats, items, 'zzz'), []))

const tags = chosenTags(['4', 'gone'], items)
check('chosenTags keeps the given order and names',
  eq(tags.map(t => [t.id, t.name]), [['4', 'Hotdog'], ['gone', null]]), JSON.stringify(tags))
check('chosenTags marks inactive products', chosenTags(['3'], items)[0].is_active === false)

const base = ['1']
const added = toggleId(base, '2')
check('toggleId appends a missing id', eq(added, ['1', '2']))
check('toggleId removes a present id', eq(toggleId(['1', '2'], '1'), ['2']))
check('toggleId never changes its input', eq(base, ['1']) && added !== base && toggleId(base, '1') !== base)

console.log(`\n${passed} passed, ${failed} failed`)
process.exit(failed ? 1 : 0)
