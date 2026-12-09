import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import toast from 'react-hot-toast'
import { Link } from 'react-router-dom'
import client from '../api/client'
import { formatMXN } from '../utils/money'
import { chosenTags, groupProducts, toggleId, type PickerProduct } from './rewardProductPicker'

interface LoyaltySettingsData { enabled: boolean; base_url: string; api_key_set: boolean }
interface RewardLink {
  reward_id: string; title: string; kind: 'PRODUCT' | 'POOL' | 'BILL'
  pct: number | null; amount_cents: number | null; cap_cents: number | null
  free_minutes: number | null; item_ids: string[]; category_id: string | null; summary: string
  products: string | null
}
interface Reward {
  reward_id: string; title: string; active: boolean
  exists_in_frequenteasy: boolean; link: RewardLink | null; stale: boolean
  renamed_from: string | null
}
interface ReviewItem {
  id: string; ticket_id: string; pin_hint: string; customer_name: string | null
  reward_title: string | null; created_by: string | null; amount_cents: number
  status: string; review_reason: string | null; created_at: string | null
}
interface ReviewData { items: ReviewItem[]; pending_outbox: number; last_error: string | null }

/** "30" or "30.50" -> integer cents (no float math). Empty -> null. NaN marks bad input. */
export function pesosToCents(text: string): number | null {
  const s = text.trim().replace(/^\$/, '')
  if (!s) return null
  const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec(s)
  if (!m) return NaN
  return parseInt(m[1], 10) * 100 + parseInt((m[2] || '').padEnd(2, '0') || '0', 10)
}
const centsToPesos = (c: number | null | undefined) =>
  c == null ? '' : (c % 100 === 0 ? String(c / 100) : (c / 100).toFixed(2))

const errMsg = (e: any, fallback: string) => e?.response?.data?.message || fallback

/** The reward list and the ribbon read the same links: refresh both together. */
const refreshRewards = (qc: ReturnType<typeof useQueryClient>) => {
  qc.invalidateQueries({ queryKey: ['loyalty-rewards'] })
  qc.invalidateQueries({ queryKey: ['loyalty-notices'] })
}

/** The form that links one frequenteasy reward to something the POS gives. */
function LinkForm({ reward, onClose }: { reward: Reward; onClose: () => void }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const l = reward.link
  const [kind, setKind] = useState<'PRODUCT' | 'POOL' | 'BILL'>(l?.kind || 'PRODUCT')
  const [mode, setMode] = useState<'pct' | 'amount'>(l?.amount_cents != null ? 'amount' : 'pct')
  const [pct, setPct] = useState(l?.pct != null ? String(l.pct) : '')
  const [amount, setAmount] = useState(centsToPesos(l?.amount_cents))
  const [cap, setCap] = useState(centsToPesos(l?.cap_cents))
  const [minutes, setMinutes] = useState(l?.free_minutes != null ? String(l.free_minutes) : '')
  const [target, setTarget] = useState<'items' | 'category'>(l?.category_id ? 'category' : 'items')
  const [itemIds, setItemIds] = useState<string[]>(l?.item_ids || [])
  const [categoryId, setCategoryId] = useState(l?.category_id || '')

  const { data: itemsData, isError: itemsFailed } = useQuery<any[]>({
    queryKey: ['all-items'],
    queryFn: () => client.get('/menu/items', { params: { include_inactive: true } }).then(r => r.data),
    enabled: kind === 'PRODUCT',
  })
  const items = itemsData ?? []
  const itemsLoaded = itemsData !== undefined   // a kept list still names saved products after a failed refetch
  const { data: categories = [] } = useQuery<any[]>({
    queryKey: ['categories'],
    queryFn: () => client.get('/menu/categories').then(r => r.data),
    enabled: kind === 'PRODUCT',
  })

  const save = useMutation({
    mutationFn: (body: any) => client.put(`/loyalty/rewards/${encodeURIComponent(reward.reward_id)}`, body),
    onSuccess: () => {
      toast.success(t('loyalty.linkSaved'))
      refreshRewards(qc)
      onClose()
    },
    onError: (e: any) => toast.error(errMsg(e, t('loyalty.saveError'))),
  })

  const submit = () => {
    const body: any = { kind, title: reward.title }
    if (kind === 'POOL') {
      const m = parseInt(minutes, 10)
      if (!/^\d+$/.test(minutes.trim()) || !(m >= 1 && m <= 600)) return toast.error(t('loyalty.badMinutes'))
      body.free_minutes = m
    } else {
      if (mode === 'pct') {
        const p = parseInt(pct, 10)
        if (!/^\d+$/.test(pct.trim()) || !(p >= 1 && p <= 100)) return toast.error(t('loyalty.badPct'))
        body.pct = p
      } else {
        const c = pesosToCents(amount)
        if (c == null || Number.isNaN(c) || c <= 0) return toast.error(t('loyalty.badAmount'))
        body.amount_cents = c
      }
      if (kind === 'BILL' && mode === 'pct' && cap.trim()) {
        const c = pesosToCents(cap)
        if (c == null || Number.isNaN(c) || c <= 0) return toast.error(t('loyalty.badAmount'))
        body.cap_cents = c
      }
      if (kind === 'PRODUCT') {
        if (target === 'items') {
          if (!itemIds.length) return toast.error(t('loyalty.pickProducts'))
          body.item_ids = itemIds
        } else {
          if (!categoryId) return toast.error(t('loyalty.pickProducts'))
          body.category_id = categoryId
        }
      }
    }
    save.mutate(body)
  }

  const input = 'bg-slate-900 border border-slate-600 rounded-lg px-2 py-1.5 text-sm'
  const radio = (v: string, cur: string, set: (x: any) => void, label: string) => (
    <label className="flex items-center gap-1.5 text-sm">
      <input type="radio" checked={cur === v} onChange={() => set(v)} /> {label}
    </label>
  )
  return (
    <div className="mt-3 p-3 bg-slate-900/60 rounded-xl border border-slate-700 space-y-3">
      <div className="text-sm font-semibold">{reward.title}</div>
      <div className="flex flex-wrap gap-4">
        {radio('PRODUCT', kind, setKind, t('loyalty.kindProduct'))}
        {radio('POOL', kind, setKind, t('loyalty.kindPool'))}
        {radio('BILL', kind, setKind, t('loyalty.kindBill'))}
      </div>

      {kind === 'POOL' && (
        <label className="block text-sm">
          <span className="text-slate-400 block mb-1">{t('loyalty.minutes')}</span>
          <input value={minutes} onChange={e => setMinutes(e.target.value)} inputMode="numeric" className={`${input} w-28`} />
        </label>
      )}

      {kind !== 'POOL' && (
        <div className="space-y-2">
          <div className="flex flex-wrap gap-4">
            {radio('pct', mode, setMode, t('loyalty.byPct'))}
            {radio('amount', mode, setMode, t('loyalty.byAmount'))}
          </div>
          {mode === 'pct' ? (
            <label className="block text-sm">
              <span className="text-slate-400 block mb-1">{t('loyalty.pct')}</span>
              <input value={pct} onChange={e => setPct(e.target.value)} inputMode="numeric" className={`${input} w-28`} />
            </label>
          ) : (
            <label className="block text-sm">
              <span className="text-slate-400 block mb-1">{t('loyalty.amountPesos')}</span>
              <input value={amount} onChange={e => setAmount(e.target.value)} inputMode="decimal" className={`${input} w-28`} />
            </label>
          )}
          {kind === 'BILL' && mode === 'pct' && (
            <label className="block text-sm">
              <span className="text-slate-400 block mb-1">{t('loyalty.capPesos')}</span>
              <input value={cap} onChange={e => setCap(e.target.value)} inputMode="decimal" className={`${input} w-28`} />
            </label>
          )}
        </div>
      )}

      {kind === 'PRODUCT' && (
        <div className="space-y-2">
          <div className="flex flex-wrap gap-4">
            {radio('items', target, setTarget, t('loyalty.targetItems'))}
            {radio('category', target, setTarget, t('loyalty.targetCategory'))}
          </div>
          {target === 'items' ? (
            <ProductPicker items={items} status={itemsLoaded ? 'ready' : itemsFailed ? 'error' : 'loading'}
              categories={categories} itemIds={itemIds} setItemIds={setItemIds} inputClass={input} />
          ) : (
            <select value={categoryId} onChange={e => setCategoryId(e.target.value)} className={`${input} w-full`}>
              <option value="">—</option>
              {categories.map((c: any) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          )}
        </div>
      )}

      <div className="flex gap-2">
        <button onClick={submit} disabled={save.isPending}
          className="bg-sky-600 hover:bg-sky-500 disabled:opacity-50 rounded-lg px-4 py-2 text-sm font-semibold">
          {t('loyalty.save')}
        </button>
        <button onClick={onClose} className="bg-slate-700 hover:bg-slate-600 rounded-lg px-4 py-2 text-sm">
          {t('loyalty.cancel')}
        </button>
      </div>
    </div>
  )
}

/** "Productos" picker: chosen tags, search (case/accent blind), list grouped by category with checkboxes. */
function ProductPicker({ items, status, categories, itemIds, setItemIds, inputClass }: {
  items: PickerProduct[]
  /** Until the menu list has loaded, saved products cannot be named: never call them missing then. */
  status: 'loading' | 'error' | 'ready'
  categories: { id: string; name: string }[]
  itemIds: string[]
  setItemIds: (ids: string[]) => void
  inputClass: string
}) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const ready = status === 'ready'
  const groups = ready ? groupProducts(categories, items, query) : []
  const tags = chosenTags(itemIds, items)
  const picked = new Set(itemIds)
  return (
    <div className="space-y-2">
      {tags.length > 0 && (
        <div className="space-y-1">
          <div className="text-xs text-slate-400">{t('loyalty.chosen', { count: tags.length })}</div>
          <div data-testid="chosen-tags" className="flex flex-wrap gap-1.5">
            {tags.map(tag => {
              const missing = ready && tag.name == null
              const label = tag.name ?? (missing ? t('loyalty.missingProduct') : '…')
              return (
                <button key={tag.id} type="button" onClick={() => setItemIds(toggleId(itemIds, tag.id))}
                  aria-label={t('loyalty.removeProduct', { name: label })}
                  className={`flex items-center gap-1 rounded-full px-2.5 py-1 text-xs bg-sky-900/60 border border-sky-700 hover:bg-red-900/60 hover:border-red-700 ${missing ? 'italic text-amber-200' : ''} ${!tag.is_active ? 'opacity-60' : ''}`}>
                  <span className="break-all text-left">{label}</span>
                  <span aria-hidden="true">✕</span>
                </button>
              )
            })}
          </div>
        </div>
      )}
      <input type="search" value={query} onChange={e => setQuery(e.target.value)}
        placeholder={t('loyalty.searchProducts')} className={`${inputClass} w-full`} />
      <div data-testid="product-list" className="max-h-72 overflow-y-auto rounded-lg border border-slate-600 bg-slate-900 p-2 space-y-2">
        {status === 'loading' && <div className="text-sm text-slate-400 px-1 py-2">{t('loyalty.loadingProducts')}</div>}
        {status === 'error' && <div className="text-sm text-red-300 px-1 py-2">{t('loyalty.loadProductsError')}</div>}
        {ready && groups.length === 0 && query.trim() !== '' && (
          <div className="text-sm text-slate-400 px-1 py-2">{t('loyalty.noProductMatch', { q: query.trim() })}</div>
        )}
        {groups.map(g => (
          <div key={g.id ?? '__none__'}>
            <div className="text-xs font-semibold uppercase tracking-wide text-slate-400 px-1 pb-1">{g.name ?? t('loyalty.noCategory')}</div>
            {g.items.map(it => (
              <label key={it.id} className={`flex items-center gap-2 rounded px-1 py-1.5 text-sm hover:bg-slate-800 cursor-pointer ${!it.is_active ? 'opacity-50' : ''}`}>
                <input type="checkbox" checked={picked.has(it.id)} onChange={() => setItemIds(toggleId(itemIds, it.id))} />
                <span className="min-w-0 break-words">{it.name}</span>
                {!it.is_active && <span className="text-xs text-slate-400">({t('loyalty.inactive')})</span>}
              </label>
            ))}
          </div>
        ))}
      </div>
    </div>
  )
}

function ReviewRow({ item }: { item: ReviewItem }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [note, setNote] = useState('')
  const resolve = useMutation({
    mutationFn: () => client.post(`/loyalty/review/${encodeURIComponent(item.id)}/resolve`, { note }),
    onSuccess: () => {
      toast.success(t('loyalty.resolved'))
      qc.invalidateQueries({ queryKey: ['loyalty-review'] })
    },
    onError: (e: any) => toast.error(errMsg(e, t('loyalty.saveError'))),
  })
  return (
    <li className="bg-slate-900/60 border border-slate-700 rounded-xl p-3 text-sm">
      <div className="flex flex-wrap justify-between gap-2">
        <span className="font-semibold">{item.reward_title || '—'}</span>
        <span>{formatMXN(item.amount_cents)}</span>
      </div>
      <div className="text-slate-400 text-xs mt-1 space-x-3">
        <Link to={`/ticket/${item.ticket_id}`} className="text-sky-400 underline">{t('loyalty.ticket')}</Link>
        <span>{t('loyalty.pin')} {item.pin_hint}</span>
        {item.created_by && <span>{t('loyalty.manager')}: {item.created_by}</span>}
      </div>
      {item.review_reason && <div className="text-amber-300 text-xs mt-1">{item.review_reason}</div>}
      {open ? (
        <div className="mt-2 space-y-2">
          <textarea value={note} onChange={e => setNote(e.target.value)} rows={2} maxLength={500}
            placeholder={t('loyalty.notePlaceholder')}
            className="w-full bg-slate-900 border border-slate-600 rounded-lg p-2 text-sm" />
          <div className="flex gap-2">
            <button onClick={() => resolve.mutate()} disabled={resolve.isPending || !note.trim()}
              className="bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 rounded-lg px-3 py-1.5 text-sm font-semibold">
              {t('loyalty.markResolved')}
            </button>
            <button onClick={() => setOpen(false)} className="bg-slate-700 hover:bg-slate-600 rounded-lg px-3 py-1.5 text-sm">
              {t('loyalty.cancel')}
            </button>
          </div>
        </div>
      ) : (
        <button onClick={() => setOpen(true)} className="mt-2 bg-slate-700 hover:bg-slate-600 rounded-lg px-3 py-1.5 text-sm">
          {t('loyalty.markResolved')}
        </button>
      )}
    </li>
  )
}

/** Configuración → Lealtad (owner only). */
/** frequenteasy rewards and what each gives. Read-only for managers. */
function RewardList({ rewards, readOnly = false }: { rewards: Reward[]; readOnly?: boolean }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [editing, setEditing] = useState<string | null>(null)
  const unlink = useMutation({
    mutationFn: (id: string) => client.delete(`/loyalty/rewards/${encodeURIComponent(id)}`),
    onSuccess: () => { toast.success(t('loyalty.unlinked')); refreshRewards(qc) },
    onError: (e: any) => toast.error(errMsg(e, t('loyalty.saveError'))),
  })
  const acceptName = useMutation({
    mutationFn: (id: string) => client.post(`/loyalty/rewards/${encodeURIComponent(id)}/ack`),
    onSuccess: () => { toast.success(t('loyalty.nameAccepted')); refreshRewards(qc) },
    onError: (e: any) => toast.error(errMsg(e, t('loyalty.saveError'))),
  })
  const stale = rewards.some(r => r.stale)
  const what = (r: Reward) => {
    if (!r.link) return t('loyalty.unlinkedLabel')
    return r.link.products ? `${r.link.summary} · ${r.link.products}` : r.link.summary
  }

  return (
    <>
      <div className="font-semibold text-sm mb-2">{t('loyalty.rewards')}</div>
      {readOnly && <div className="text-xs text-slate-400 mb-2">{t('loyalty.readOnlyNote')}</div>}
      {stale && (
        <div className="mb-2 text-xs bg-amber-900/40 border border-amber-700 text-amber-200 rounded-lg px-3 py-2">
          {t('loyalty.stale')}
        </div>
      )}
      {rewards.length === 0 && <div className="text-sm text-slate-400">{t('loyalty.noRewards')}</div>}
      <ul className="space-y-2">
        {rewards.map(r => (
          <li key={r.reward_id} className="bg-slate-900/40 border border-slate-700 rounded-xl p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="text-sm font-semibold">
                  {r.title}
                  {!r.exists_in_frequenteasy && (
                    <span className="ml-2 text-xs bg-red-900/50 text-red-300 rounded px-1.5 py-0.5">{t('loyalty.gone')}</span>
                  )}
                  {r.exists_in_frequenteasy && r.active && !r.link && (
                    <span className="ml-2 text-xs bg-amber-900/50 text-amber-200 rounded px-1.5 py-0.5">{t('loyalty.newBadge')}</span>
                  )}
                </div>
                <div className={`text-xs ${r.link ? 'text-slate-400' : 'text-amber-300'}`}>{what(r)}</div>
              </div>
              {!readOnly && (
                <div className="flex gap-2">
                  <button onClick={() => setEditing(editing === r.reward_id ? null : r.reward_id)}
                    className="bg-slate-700 hover:bg-slate-600 rounded-lg px-3 py-1.5 text-sm">
                    {r.link ? t('loyalty.edit') : t('loyalty.link')}
                  </button>
                  {r.link && (
                    <button onClick={() => { if (window.confirm(t('loyalty.confirmUnlink'))) unlink.mutate(r.reward_id) }}
                      className="bg-slate-700 hover:bg-red-700 rounded-lg px-3 py-1.5 text-sm">
                      {t('loyalty.unlink')}
                    </button>
                  )}
                </div>
              )}
            </div>
            {r.renamed_from && (
              <div className="mt-2 text-xs bg-amber-900/40 border border-amber-700 text-amber-200 rounded-lg px-3 py-2 flex flex-wrap items-center gap-x-3 gap-y-1">
                <span>{t('loyalty.renamed', { old: r.renamed_from })}</span>
                {!readOnly && (
                  <button onClick={() => acceptName.mutate(r.reward_id)} disabled={acceptName.isPending}
                    className="bg-amber-700 hover:bg-amber-600 disabled:opacity-50 text-white rounded-md px-2 py-1 font-semibold">
                    {t('loyalty.nameOk')}
                  </button>
                )}
              </div>
            )}
            {!readOnly && editing === r.reward_id && <LinkForm key={r.reward_id} reward={r} onClose={() => setEditing(null)} />}
          </li>
        ))}
      </ul>
    </>
  )
}

/** Managers: the reward list only (no address, key, links or review). Hidden while loyalty is off. */
export function LoyaltyRewardsReadOnly() {
  const { data: rewards } = useQuery<Reward[]>({
    queryKey: ['loyalty-rewards'],
    queryFn: () => client.get('/loyalty/rewards').then(r => r.data),
    retry: false,
  })
  if (!rewards) return null
  return (
    <div id="lealtad" className="bg-slate-800 rounded-2xl p-5 border border-slate-700 mb-4 scroll-mt-4">
      <RewardList rewards={rewards} readOnly />
    </div>
  )
}

export function LoyaltySettings() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [url, setUrl] = useState<string | null>(null)
  const [key, setKey] = useState('')
  const [changingKey, setChangingKey] = useState(false)
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null)

  const { data: cfg } = useQuery<LoyaltySettingsData>({
    queryKey: ['loyalty-settings'],
    queryFn: () => client.get('/loyalty/settings').then(r => r.data),
  })
  const enabled = !!cfg?.enabled
  const { data: rewards } = useQuery<Reward[]>({
    queryKey: ['loyalty-rewards'],
    queryFn: () => client.get('/loyalty/rewards').then(r => r.data),
    enabled,
    retry: false,
  })
  const { data: review } = useQuery<ReviewData>({
    queryKey: ['loyalty-review'],
    queryFn: () => client.get('/loyalty/review').then(r => r.data),
    refetchInterval: 60_000,
  })

  const saveCfg = useMutation({
    mutationFn: (body: any) => client.put('/loyalty/settings', body).then(r => r.data),
    onSuccess: () => {
      toast.success(t('loyalty.saved'))
      setKey(''); setChangingKey(false)
      qc.invalidateQueries({ queryKey: ['loyalty-settings'] })
      refreshRewards(qc)
    },
    onError: (e: any) => toast.error(errMsg(e, t('loyalty.saveError'))),
  })
  const test = useMutation({
    mutationFn: () => client.post('/loyalty/test').then(r => r.data),
    onSuccess: (d: any) => {
      setTestResult(d.ok
        ? { ok: true, text: t('loyalty.testOk', { count: d.rewards_count }) }
        : { ok: false, text: d.message || t('loyalty.testFail') })
      if (d.ok) refreshRewards(qc)
    },
    onError: (e: any) => setTestResult({ ok: false, text: errMsg(e, t('loyalty.testFail')) }),
  })

  if (!cfg) return null
  const urlValue = url ?? cfg.base_url
  const saveConnection = () => {
    const body: any = { base_url: urlValue }
    if (key.trim()) body.api_key = key.trim()
    saveCfg.mutate(body)
  }
  const keyEditable = !cfg.api_key_set || changingKey
  const input = 'w-full bg-slate-900 border border-slate-600 rounded-lg px-3 py-2 text-sm'

  return (
    <div id="lealtad" className="bg-slate-800 rounded-2xl p-5 border border-slate-700 mb-4 scroll-mt-4">
      <div className="font-semibold mb-3">🎁 {t('loyalty.title')}</div>

      <label className="flex items-center gap-2 text-sm mb-3">
        <input type="checkbox" checked={enabled} disabled={saveCfg.isPending}
          onChange={e => saveCfg.mutate({ enabled: e.target.checked })} />
        {t('loyalty.enable')}
      </label>

      <div className="space-y-3">
        <label className="block text-sm">
          <span className="text-slate-400 block mb-1">{t('loyalty.url')}</span>
          <input value={urlValue} onChange={e => setUrl(e.target.value)} placeholder="https://" className={input} />
        </label>
        <div className="text-sm">
          <span className="text-slate-400 block mb-1">{t('loyalty.key')}</span>
          {keyEditable ? (
            <input type="password" autoComplete="new-password" value={key} onChange={e => setKey(e.target.value)} className={input} />
          ) : (
            <div className="flex items-center gap-3">
              <span className="text-emerald-400">{t('loyalty.keySet')}</span>
              <button onClick={() => setChangingKey(true)} className="bg-slate-700 hover:bg-slate-600 rounded-lg px-3 py-1.5 text-sm">
                {t('loyalty.change')}
              </button>
            </div>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          <button onClick={saveConnection} disabled={saveCfg.isPending}
            className="bg-sky-600 hover:bg-sky-500 disabled:opacity-50 rounded-lg px-4 py-2 text-sm font-semibold">
            {t('loyalty.save')}
          </button>
          <button onClick={() => { setTestResult(null); test.mutate() }} disabled={test.isPending}
            className="bg-slate-700 hover:bg-slate-600 disabled:opacity-50 rounded-lg px-4 py-2 text-sm font-semibold">
            {t('loyalty.test')}
          </button>
        </div>
        {testResult && (
          <div className={`text-sm ${testResult.ok ? 'text-emerald-400' : 'text-red-400'}`}>{testResult.text}</div>
        )}
      </div>

      {review && (review.pending_outbox > 0 || review.last_error === 'LLAVE_RECHAZADA') && (
        <div className="mt-4 text-sm space-y-1">
          {review.pending_outbox > 0 && (
            <div className="text-amber-300">{t('loyalty.pendingOutbox', { count: review.pending_outbox })}</div>
          )}
          {review.last_error === 'LLAVE_RECHAZADA' && (
            <div className="text-red-400">{t('loyalty.keyRejected')}</div>
          )}
        </div>
      )}

      {enabled && rewards && <div className="mt-5"><RewardList rewards={rewards} /></div>}

      {review && review.items.length > 0 && (
        <div className="mt-5">
          <div className="font-semibold text-sm mb-2">{t('loyalty.review')}</div>
          <ul className="space-y-2">
            {review.items.map(it => <ReviewRow key={it.id} item={it} />)}
          </ul>
        </div>
      )}
    </div>
  )
}
