import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import toast from 'react-hot-toast'
import client from '../api/client'
import { formatUnitCost } from '../utils/money'
import { useUnitCatalog } from '../hooks/useUnitCatalog'

const FACTOR: Record<string, number> = { kilogramo: 1000, gramo: 1, litro: 1000, ml: 1 }

interface Item {
  id: string; name: string; base_unit_key: string; stock_quantity: number
  unit_cost_cents: number; purchase_unit_key?: string | null; purchase_pack_size?: number
  portion_size?: number | null
}

/** Round for display and for the amount typed back into an input. */
const round = (n: number, dp = 2) => Math.round(n * 10 ** dp) / 10 ** dp

/**
 * 🔪 Porcionar (batch E8). The kitchen says how many bags / boxes it used (the
 * amount fills in; it can be corrected for a part bag) and how many portions came
 * out. Shows output, waste and yield as you type; the owner also sees the cost
 * per portion (the bag's cost spread by weight, waste included).
 */
export default function PortionDialog({ raw, packs, isOwner, onDone, onCancel }: {
  raw: Item; packs: Item[]; isOwner: boolean; onDone: () => void; onCancel: () => void
}) {
  const { t } = useTranslation()
  const { getUnitName } = useUnitCatalog()
  const factor = FACTOR[raw.base_unit_key] ?? 1
  const unit = raw.base_unit_key === 'kilogramo' ? 'kg' : raw.base_unit_key === 'litro' ? 'l' : raw.base_unit_key === 'ml' ? 'ml' : 'g'
  const g = raw.base_unit_key === 'litro' || raw.base_unit_key === 'ml' ? 'ml' : 'g'
  const stock = Number(raw.stock_quantity)
  // How it is bought (one bag of 910 g, one box of 15 kg). Without a purchase
  // unit the amount is typed directly, as before.
  const caseSize = Number(raw.purchase_pack_size || 0)
  const byCase = !!raw.purchase_unit_key && raw.purchase_unit_key !== raw.base_unit_key && caseSize > 0
  const initialUsed = byCase && caseSize <= stock ? caseSize : Math.max(stock, 0)
  const [used, setUsed] = useState(String(initialUsed || ''))
  const [cases, setCases] = useState(byCase && initialUsed ? String(round(initialUsed / caseSize)) : '')
  const [counts, setCounts] = useState<Record<string, string>>({})
  const [notes, setNotes] = useState('')
  const [saving, setSaving] = useState(false)

  const onCases = (v: string) => {
    setCases(v)
    const n = parseFloat(v)
    setUsed(n > 0 ? String(round(n * caseSize, 4)) : '')
  }
  const onUsed = (v: string) => {
    setUsed(v)
    const n = parseFloat(v)
    if (byCase) setCases(n > 0 ? String(round(n / caseSize)) : '')
  }

  const usedNum = parseFloat(used) || 0
  const usedG = usedNum * factor
  const outG = packs.reduce((s, p) => s + (parseInt(counts[p.id] || '0') || 0) * Number(p.portion_size || 0), 0)
  const waste = usedG - outG
  const yieldPct = usedG > 0 ? outG / usedG * 100 : 0
  const costPerG = outG > 0 ? (usedNum * Number(raw.unit_cost_cents || 0)) / outG : 0
  const tooMuch = outG > usedG * 1.02
  const overStock = usedNum > stock
  const empty = stock <= 0
  const ok = !empty && usedG > 0 && outG > 0 && !tooMuch && !overStock
  const fmt = (n: number) => round(n).toLocaleString()

  const submit = async () => {
    setSaving(true)
    try {
      const r = await client.post(`/inventory/${raw.id}/portion`, {
        raw_used: usedNum, notes: notes.trim() || null,
        outputs: packs.map(p => ({ item_id: p.id, packs: parseInt(counts[p.id] || '0') || 0 })).filter(o => o.packs > 0),
      })
      toast.success(t('portion.done', { n: r.data.batch_number, pct: r.data.yield_pct }))
      onDone()
    } catch (err: any) {
      toast.error(err.response?.data?.message || t('portion.failed'))
    } finally { setSaving(false) }
  }

  const input = 'bg-slate-700 border border-slate-600 rounded-lg text-white disabled:opacity-40'

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4">
      <div className="bg-slate-800 rounded-2xl p-5 w-full max-w-md border border-orange-700 space-y-3">
        <h2 className="font-bold text-orange-300">{t('portion.title', { name: raw.name })}</h2>

        {empty && (
          <div className="rounded-lg border border-amber-600 bg-amber-950/40 px-3 py-2 text-sm text-amber-200">
            {t('portion.noStock', { name: raw.name })}
          </div>
        )}

        {/* 1. How much was used: bags / boxes, the amount fills in */}
        <div className="text-xs text-slate-400">{t('portion.stepUsed')}</div>
        {byCase && (
          <div className="flex items-center gap-2">
            <input type="number" min={0} step="any" value={cases} disabled={empty} autoFocus
              onChange={e => onCases(e.target.value)} className={`w-20 px-2 py-2 text-right ${input}`} />
            <span className="text-sm">
              × {t('portion.perPurchase', { unit: getUnitName(raw.purchase_unit_key!), size: fmt(caseSize), u: unit })}
            </span>
          </div>
        )}
        <label className="block text-xs text-slate-400">
          {t(byCase ? 'portion.amountLabel' : 'portion.amountOnly', { u: unit })}
          <input type="number" min={0} step="any" value={used} disabled={empty} autoFocus={!byCase}
            onChange={e => onUsed(e.target.value)} className={`mt-1 w-full px-3 py-2 ${input}`} />
        </label>
        <div className={`text-xs ${overStock ? 'text-red-300' : 'text-slate-500'}`}>
          {overStock ? t('portion.overStock', { stock: fmt(stock), u: unit })
                     : t('portion.equals', { amount: fmt(usedNum), stock: fmt(stock), u: unit })}
        </div>

        {/* 2. How many portions came out */}
        <div className="text-xs text-slate-400 pt-1">{t('portion.stepOut')}</div>
        {packs.map(p => {
          const n = parseInt(counts[p.id] || '0') || 0
          const size = Number(p.portion_size || 0)
          return (
            <div key={p.id} className="flex items-center gap-2">
              <span className="flex-1 text-sm">
                {p.name} <span className="text-slate-500">({p.portion_size} {g})</span>
                {packs.length === 1 && size > 0 && usedG > 0 && (
                  <span className="block text-[11px] text-slate-500">{t('portion.fits', { n: Math.floor(usedG / size) })}</span>
                )}
              </span>
              <input type="number" min={0} step={1} value={counts[p.id] ?? ''} placeholder="0" disabled={empty}
                onChange={e => setCounts({ ...counts, [p.id]: e.target.value })}
                className={`w-20 px-2 py-1.5 text-right ${input}`} />
              {isOwner && n > 0 && (
                <span className="w-24 text-right text-xs text-slate-400">
                  {t('portion.perPortion', { cost: formatUnitCost(costPerG * size) })}
                </span>
              )}
            </div>
          )
        })}
        {packs.length === 0 && <div className="text-sm text-amber-300">{t('portion.noPacks')}</div>}

        <div className={`rounded-lg border px-3 py-2 text-sm ${tooMuch ? 'border-red-600 bg-red-950/40' : 'border-slate-600 bg-slate-900/50'}`}>
          {t('portion.inPortions')}: <b>{fmt(outG / factor)} {unit}</b> · {t('portion.waste')}: <b>{fmt(Math.max(waste, 0) / factor)} {unit}</b> ·{' '}
          {t('portion.yieldPct')}: <b className={yieldPct < 85 ? 'text-amber-300' : 'text-emerald-300'}>{usedG ? fmt(yieldPct) : 0}%</b>
          {tooMuch && <div className="text-red-300 text-xs mt-1">{t('portion.tooMuch', { u: unit })}</div>}
        </div>
        <input value={notes} onChange={e => setNotes(e.target.value)} placeholder={t('portion.notes')}
          className="w-full bg-slate-700 rounded-lg px-3 py-2 text-sm" />
        <div className="flex gap-3">
          <button onClick={onCancel} className="flex-1 py-2 border border-slate-600 rounded-lg">{t('portion.cancel')}</button>
          <button onClick={submit} disabled={!ok || saving}
            className="flex-1 py-2 bg-orange-600 hover:bg-orange-500 rounded-lg font-bold disabled:opacity-40">
            {saving ? t('portion.saving') : t('portion.save')}
          </button>
        </div>
      </div>
    </div>
  )
}
