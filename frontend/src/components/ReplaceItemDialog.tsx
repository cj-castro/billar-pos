import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import toast from 'react-hot-toast'
import client from '../api/client'
import { useUnitCatalog } from '../hooks/useUnitCatalog'

export interface ItemUsage {
  recipes: { menu_item_id: string; name: string; quantity: number }[]
  modifiers: { modifier_id: string; name: string; quantity: number }[]
  packs: { id: string; name: string; portion_size: number }[]
  candidates: { id: string; name: string; base_unit_key: string; stock_quantity: number }[]
}

interface Item { id: string; name: string; base_unit_key: string; stock_quantity: number }

/**
 * 🗑️ on an item that dishes, modifiers or portion packs still use. Deleting it
 * would leave those dishes selling without deducting it, so the delete only
 * goes ahead after every use moves to a replacement: an existing item with the
 * same unit, or a new one created here as a copy (no stock).
 */
export default function ReplaceItemDialog({ item, usage, onDone, onCancel }: {
  item: Item; usage: ItemUsage; onDone: () => void; onCancel: () => void
}) {
  const { t } = useTranslation()
  const { getUnitName } = useUnitCatalog()
  const hasCandidates = usage.candidates.length > 0
  const [mode, setMode] = useState<'existing' | 'new'>(hasCandidates ? 'existing' : 'new')
  const [pick, setPick] = useState('')
  const [name, setName] = useState('')
  const [saving, setSaving] = useState(false)
  const unit = getUnitName(item.base_unit_key) || item.base_unit_key
  const stock = Number(item.stock_quantity || 0)
  const target = mode === 'existing' ? usage.candidates.find(c => c.id === pick)?.name : name.trim()
  const ok = mode === 'existing' ? !!pick : name.trim().length > 0

  const submit = async () => {
    setSaving(true)
    try {
      const q = mode === 'existing' ? `replacement_id=${encodeURIComponent(pick)}`
        : `replacement_name=${encodeURIComponent(name.trim())}`
      await client.delete(`/inventory/${item.id}?${q}`)
      toast.success(t('replace.done', { old: item.name, name: target }))
      onDone()
    } catch (err: any) {
      toast.error(err.response?.data?.message || t('replace.failed'))
    } finally { setSaving(false) }
  }

  const section = (title: string, rows: { key: string; label: string }[]) => rows.length > 0 && (
    <div>
      <div className="text-xs text-slate-400">{title}</div>
      <ul className="text-sm list-disc pl-5">{rows.map(r => <li key={r.key}>{r.label}</li>)}</ul>
    </div>
  )

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4">
      <div className="bg-slate-800 rounded-2xl p-5 w-full max-w-md border border-red-700 space-y-3 max-h-[90vh] overflow-y-auto">
        <h2 className="font-bold text-red-300">{t('replace.title', { name: item.name })}</h2>
        <p className="text-sm text-slate-300">{t('replace.intro')}</p>

        {section(t('replace.dishes'), usage.recipes.map(r => ({ key: r.menu_item_id, label: `${r.name} (${r.quantity} ${unit})` })))}
        {section(t('replace.modifiers'), usage.modifiers.map(m => ({ key: m.modifier_id, label: `${m.name} (${m.quantity} ${unit})` })))}
        {section(t('replace.packs'), usage.packs.map(p => ({ key: p.id, label: p.name })))}

        <div className="rounded-lg border border-sky-700 bg-sky-950/40 px-3 py-2 text-xs text-sky-200">
          {t('replace.renameHint')}
        </div>

        <div className="text-xs text-slate-400">{t('replace.moveTo')}</div>
        <label className="flex items-center gap-2 text-sm">
          <input type="radio" checked={mode === 'existing'} disabled={!hasCandidates} onChange={() => setMode('existing')} />
          {t('replace.existing')}
        </label>
        {mode === 'existing' && (
          <select value={pick} onChange={e => setPick(e.target.value)}
            className="w-full bg-slate-700 border border-slate-600 rounded-lg px-3 py-2 text-sm">
            <option value="">{t('replace.choose')}</option>
            {usage.candidates.map(c => <option key={c.id} value={c.id}>{c.name} · {c.stock_quantity} {unit}</option>)}
          </select>
        )}
        {!hasCandidates && <div className="text-xs text-slate-500">{t('replace.noCandidates', { unit })}</div>}
        <label className="flex items-center gap-2 text-sm">
          <input type="radio" checked={mode === 'new'} onChange={() => setMode('new')} />
          {t('replace.createNew')}
        </label>
        {mode === 'new' && (
          <>
            <input value={name} onChange={e => setName(e.target.value)} placeholder={t('replace.newName')} maxLength={100}
              className="w-full bg-slate-700 border border-slate-600 rounded-lg px-3 py-2 text-sm" />
            <div className="text-xs text-slate-500">{t('replace.newHint')}</div>
          </>
        )}

        {stock > 0 && (
          <div className="rounded-lg border border-amber-600 bg-amber-950/40 px-3 py-2 text-xs text-amber-200">
            {t('replace.stockNote', { stock, unit, name: item.name })}
          </div>
        )}

        <div className="flex gap-3">
          <button onClick={onCancel} className="flex-1 py-2 border border-slate-600 rounded-lg">{t('replace.cancel')}</button>
          <button onClick={submit} disabled={!ok || saving}
            className="flex-1 py-2 bg-red-700 hover:bg-red-600 rounded-lg font-bold disabled:opacity-40">
            {saving ? t('replace.saving') : t('replace.submit')}
          </button>
        </div>
      </div>
    </div>
  )
}
