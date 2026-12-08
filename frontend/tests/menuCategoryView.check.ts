/**
 * Rules of the Gestión del Menú category buttons and open/closed categories.
 * Plain script (no test runner): prints PASS/FAIL, exits 1 on any failure.
 * Run:  node frontend/tests/menuCategoryView.check.ts   (Node 22.6+ strips types)
 */
import {
  OPEN_CATEGORIES_KEY,
  buildCategoryView,
  loadOpenCategories,
  parseOpenCategories,
  saveOpenCategories,
} from '../src/pages/manager/menuCategoryView.ts'

let passed = 0
let failed = 0
function check(label: string, cond: boolean, detail = ''): void {
  if (cond) passed++
  else failed++
  console.log(`${cond ? 'PASS' : 'FAIL'}  ${label}${detail ? `  -- ${detail}` : ''}`)
}
const same = (s: Set<string>, arr: string[]) => s.size === arr.length && arr.every(x => s.has(x))

const cats = [{ id: 'A', name: 'Cerveza Artesanal' }, { id: 'B', name: 'Comida' }, { id: 'C', name: 'Promociones' }]
const items = [
  { id: '1', category_id: 'A', name: 'Fortuna Stout' },
  { id: '2', category_id: 'A', name: 'Jabali Bock' },
  { id: '3', category_id: 'B', name: 'Hotdog' },
]
const none = new Set<string>()
const view = (query: string, selectedId: string | null, openIds: Set<string> = none, selectedOpen = true) =>
  buildCategoryView(cats, items, { query, selectedId, openIds, selectedOpen })

let v = view('', null)
check('todas, closed: every category is a row, all closed, empty one included',
  v.rows.length === 3 && v.rows.every(r => !r.open) && v.rows[2].items.length === 0 && v.selectedId === null,
  JSON.stringify(v.rows.map(r => [r.category.id, r.open, r.items.length])))
check('todas, closed: order kept', v.rows.map(r => r.category.id).join() === 'A,B,C')

v = view('', null, new Set(['B']))
check('remembered open: only B open', v.rows.map(r => r.open).join() === 'false,true,false')

v = view('', 'A')
check('select: only A, open, both items, without saving it as open',
  v.rows.length === 1 && v.rows[0].category.id === 'A' && v.rows[0].open && v.rows[0].items.length === 2
  && v.selectedId === 'A' && !v.noMatchInSelected)

v = view('', 'A', none, false)
check('selected but closed by its title: still the only row, closed',
  v.rows.length === 1 && v.rows[0].category.id === 'A' && !v.rows[0].open)

v = view('', 'A', new Set(['A']), false)
check('selected, closed for this visit, but saved open: open', v.rows[0].open)

v = view('', null, none, false)
check('Todas ignores the selection flag', v.rows.every(r => !r.open))

v = view('', 'gone')
check('stale selection: falls back to Todas', v.rows.length === 3 && v.selectedId === null)

v = view('  STOUT ', null)
check('search opens: only A, open, one item, though stored closed',
  v.rows.length === 1 && v.rows[0].category.id === 'A' && v.rows[0].open && v.rows[0].items.length === 1
  && v.rows[0].items[0].name === 'Fortuna Stout' && !v.noMatchInSelected)

v = view('bock', 'B')
check('search inside selected / no match in selected: 0 rows, flagged',
  v.rows.length === 0 && v.noMatchInSelected === true)

v = view('bock', 'A')
check('no match in selected: a match is not flagged',
  v.rows.length === 1 && v.rows[0].items.length === 1 && v.noMatchInSelected === false)

v = view('zzz', null)
check('search with no match and no selection: 0 rows, not flagged', v.rows.length === 0 && !v.noMatchInSelected)

check('bad storage: null', parseOpenCategories(null).size === 0)
check('bad storage: not JSON', parseOpenCategories('x').size === 0)
check('bad storage: object', parseOpenCategories('{}').size === 0)
check('bad storage: numbers', parseOpenCategories('[1,2]').size === 0)
check('bad storage: good array', same(parseOpenCategories('["a","b"]'), ['a', 'b']))

const throwing = {
  getItem: (): string | null => { throw new Error('denied') },
  setItem: (): void => { throw new Error('quota') },
}
let threw = false
let loaded = new Set<string>(['x'])
try {
  loaded = loadOpenCategories(throwing)
  saveOpenCategories(new Set(['a']), throwing)
} catch {
  threw = true
}
check('storage throws: load gives empty, save does not throw', !threw && loaded.size === 0)

const mem = new Map<string, string>()
const fake = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, val: string) => { mem.set(k, val) } }
saveOpenCategories(new Set(['a', 'b']), fake)
check('round trip: stored under the fixed key and read back',
  OPEN_CATEGORIES_KEY === 'menuMgmt.openCategories.v1' && mem.has(OPEN_CATEGORIES_KEY)
  && same(loadOpenCategories(fake), ['a', 'b']))

console.log(`\n${passed} passed, ${failed} failed`)
process.exit(failed ? 1 : 0)
