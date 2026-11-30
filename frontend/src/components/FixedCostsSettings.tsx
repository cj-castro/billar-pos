import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import client from '../api/client'
import { formatMXN } from '../utils/money'
import { PesoInput } from './PesoInput'
import { QueryState } from './QueryState'

/**
 * Configuración → Costos fijos mensuales (owner only).
 * Rent, payroll, power, taxes... Net profit and the break-even point in
 * Analítica → Rentabilidad depend on these, and every pool hall enters its own:
 * a new install starts with none. Same API as before (/analytics/fixed-costs,
 * owner only, audited); removing a cost sets is_active=false.
 * A change applies to all past months (no dates per cost).
 */
export function FixedCostsSettings() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const list = useQuery<any>({
    queryKey: ['an-fixed'],
    queryFn: () => client.get('/analytics/fixed-costs').then(r => r.data),
  })
  const [edit, setEdit] = useState<Record<string, number>>({})      // id -> cents being edited
  const [nuevo, setNuevo] = useState({ concepto: '', categoria: '', cents: 0 })
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['an-fixed'] })
    qc.invalidateQueries({ queryKey: ['an-rent'] })
    qc.invalidateQueries({ queryKey: ['home'] })
  }
  const run = async (fn: () => Promise<any>) => {
    setBusy(true); setErr(null)
    try { await fn(); refresh() } catch (e: any) {
      // Server errors: its own message if it sent one, else our translated text (never
      // axios's English "Request failed with status code 500"). Local checks throw Error.
      setErr(e.response ? (e.response.data?.error || e.response.data?.message || t('fixedCosts.saveError'))
                        : (e.message || t('fixedCosts.saveError')))
    } finally { setBusy(false) }
  }
  const stopEdit = (id: string) => setEdit(prev => { const n = { ...prev }; delete n[id]; return n })
  // An empty amount field reads as $0: ask before saving $0, so clearing the
  // field by mistake can't wipe the rent out of the profit numbers.
  const zeroOk = (cents: number) => cents > 0 || window.confirm(t('fixedCosts.confirmZero'))
  const save = (c: any) => run(async () => {
    const cents = edit[c.id] ?? 0
    if (!zeroOk(cents)) return
    await client.put(`/analytics/fixed-costs/${c.id}`, { mensual_cents: cents })
    stopEdit(c.id)
  })
  const remove = (c: any) => {
    if (!window.confirm(t('fixedCosts.confirmRemove', { name: c.concepto }))) return
    run(() => client.put(`/analytics/fixed-costs/${c.id}`, { mensual_cents: c.mensual_cents, is_active: false }))
  }
  const add = () => run(async () => {
    if (!nuevo.concepto.trim()) throw new Error(t('fixedCosts.invalid'))
    if (!zeroOk(nuevo.cents)) return
    await client.post('/analytics/fixed-costs', {
      concepto: nuevo.concepto.trim(), categoria: nuevo.categoria.trim() || undefined,
      mensual_cents: nuevo.cents,
    })
    setNuevo({ concepto: '', categoria: '', cents: 0 })
  })

  const d = list.data
  return (
    <div id="costos-fijos" className="bg-slate-800 rounded-2xl p-5 border border-slate-700 mb-4 scroll-mt-4">
      <div className="flex justify-between items-baseline mb-1">
        <div className="font-semibold">🏠 {t('fixedCosts.title')}</div>
        {d && <div className="font-mono text-sm">{t('fixedCosts.perMonth', { amount: formatMXN(d.total_mensual_cents) })}</div>}
      </div>
      <p className="text-xs text-slate-400 mb-3">{t('fixedCosts.help')}</p>
      <QueryState query={list}>
        {err && <div className="text-sm text-red-300 mb-2">⚠ {err}</div>}
        {d && d.conceptos.length === 0 && (
          <div className="text-sm text-amber-300 mb-2">{t('fixedCosts.empty')}</div>
        )}
        <ul className="divide-y divide-slate-700/60">
          {d?.conceptos.map((c: any) => (
            <li key={c.id} className="py-2 flex items-center gap-2">
              <div className="flex-1 min-w-0">
                <div className="truncate">{c.concepto}</div>
                <div className="text-xs text-slate-400">
                  {c.categoria}
                  {d.total_mensual_cents > 0 && ` · ${(c.mensual_cents / d.total_mensual_cents * 100).toFixed(1)}%`}
                </div>
              </div>
              {edit[c.id] == null ? (
                <>
                  <button onClick={() => setEdit({ ...edit, [c.id]: c.mensual_cents })}
                    className="font-mono hover:text-sky-300">{formatMXN(c.mensual_cents)} ✏️</button>
                  <button onClick={() => remove(c)} disabled={busy}
                    className="text-xs text-red-400 hover:text-red-300">{t('fixedCosts.remove')}</button>
                </>
              ) : (
                <form className="flex items-center gap-1" onSubmit={e => { e.preventDefault(); save(c) }}>
                  <PesoInput cents={edit[c.id]} autoFocus className="w-32"
                    onChange={v => setEdit({ ...edit, [c.id]: v })} />
                  <button disabled={busy} className="text-xs bg-emerald-700 px-2 py-1 rounded">OK</button>
                  <button type="button" onClick={() => stopEdit(c.id)} className="text-xs text-slate-400">✕</button>
                </form>
              )}
            </li>
          ))}
        </ul>
        <form className="grid grid-cols-2 gap-2 mt-3" onSubmit={e => { e.preventDefault(); add() }}>
          <input value={nuevo.concepto} onChange={e => setNuevo({ ...nuevo, concepto: e.target.value })}
            placeholder={t('fixedCosts.newConcept')}
            className="col-span-2 bg-slate-700 border border-slate-600 rounded-lg px-3 py-2 text-sm" />
          <input value={nuevo.categoria} onChange={e => setNuevo({ ...nuevo, categoria: e.target.value })}
            placeholder={t('fixedCosts.category')}
            className="bg-slate-700 border border-slate-600 rounded-lg px-3 py-2 text-sm" />
          <PesoInput cents={nuevo.cents} placeholder={t('fixedCosts.monthly')}
            onChange={v => setNuevo({ ...nuevo, cents: v })} />
          <button disabled={busy}
            className="col-span-2 bg-sky-700 hover:bg-sky-600 px-3 py-2 rounded-lg text-sm font-semibold disabled:opacity-50">
            {t('fixedCosts.add')}</button>
        </form>
      </QueryState>
    </div>
  )
}
