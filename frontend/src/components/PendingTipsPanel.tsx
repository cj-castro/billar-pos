import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import toast from 'react-hot-toast'
import client from '../api/client'
import ManagerPinDialog from './ManagerPinDialog'
import { formatMXN, pesosToCents } from '../utils/money'
import { formatLocal } from '../utils/venue'

const cents = formatMXN

type Source = 'DRAWER' | 'OUTSIDE'

/** Owner-only block on the Caja page: tips the drawer could not cover at close
 *  (per area), the last moves, and a form to pay them. The owner must choose
 *  where the money comes from: today's open drawer (the server subtracts it
 *  from that drawer's expected cash) or outside it (owner's pocket, safe).
 *  registerOpen: a register is open now; "from the drawer" needs one. */
export default function PendingTipsPanel({ registerOpen }: { registerOpen: boolean }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [amount, setAmount] = useState('')
  const [note, setNote] = useState('')
  const [source, setSource] = useState<Source | null>(null)
  const [payCents, setPayCents] = useState(0)
  const [pinOpen, setPinOpen] = useState(false)
  const [saving, setSaving] = useState(false)

  const { data, isError } = useQuery({
    queryKey: ['tip-debt'],
    queryFn: () => client.get('/cash/tip-debt').then(r => r.data),
  })

  const balance: number = data?.balance_cents ?? 0
  const moves: any[] = data?.moves ?? []

  const kindLabel = (k: string) =>
    k === 'OWED_AT_CLOSE' ? t('cash.pendingTips.kindOwed')
      : k === 'PAID_AT_CLOSE' ? t('cash.pendingTips.kindPaidClose')
      : k === 'PAID_FROM_DRAWER' ? t('cash.pendingTips.kindPaidDrawer')
      : t('cash.pendingTips.kindPaidOwner')

  // "From the drawer" chosen, then the register closed: the choice is void.
  const chosen: Source | null = source === 'DRAWER' && !registerOpen ? null : source

  const handleStart = () => {
    const amt = pesosToCents(amount)
    if (amt == null || amt <= 0) return toast.error(t('cash.pendingTips.amountInvalid'))
    if (!note.trim()) return toast.error(t('cash.pendingTips.noteMissing'))
    if (!chosen) return toast.error(t('cash.pendingTips.sourceMissing'))
    setPayCents(amt)
    setPinOpen(true)
  }

  const handlePay = async (_managerId: string, _managerName: string, pin: string) => {
    setPinOpen(false)
    setSaving(true)
    try {
      await client.post('/cash/tip-debt/payments', { amount_cents: payCents, note: note.trim(), pin, source: chosen })
      toast.success(t('cash.pendingTips.paid'))
      setAmount(''); setNote(''); setSource(null)
      qc.invalidateQueries({ queryKey: ['tip-debt'] })
      qc.invalidateQueries({ queryKey: ['cash-summary'] })
      qc.invalidateQueries({ queryKey: ['cash-status'] })
      qc.invalidateQueries({ queryKey: ['cash-sessions'] })
    } catch (err: any) {
      const d = err.response?.data
      toast.error(d?.message || d?.error || t('cash.pendingTips.payFailed'))
    } finally { setSaving(false) }
  }

  return (
    <div className="bg-slate-800 rounded-2xl p-5 mb-4 border border-slate-700">
      <h2 className="font-bold mb-1">💝 {t('cash.pendingTips.title')}</h2>
      <p className="text-xs text-slate-400 mb-3">{t('cash.pendingTips.help')}</p>
      {isError && <div className="text-sm text-red-300">{t('cash.pendingTips.loadFailed')}</div>}
      {data && (
        <>
          <div className="flex justify-between font-bold">
            <span>{t('cash.pendingTips.balance')}</span>
            <span className={`font-mono ${balance > 0 ? 'text-amber-400' : 'text-slate-400'}`}>{cents(balance)}</span>
          </div>
          {balance > 0 ? (
            <div className="grid grid-cols-3 gap-2 mt-2 text-sm">
              {[
                { label: t('cash.pendingTips.floor'), v: data.floor_cents },
                { label: t('cash.pendingTips.bar'), v: data.bar_cents },
                { label: t('cash.pendingTips.kitchen'), v: data.kitchen_cents },
              ].map(r => (
                <div key={r.label} className="bg-slate-900 rounded-lg p-2 text-center">
                  <div className="text-xs text-slate-400">{r.label}</div>
                  <div className="font-mono">{cents(r.v ?? 0)}</div>
                </div>
              ))}
            </div>
          ) : (
            <div className="text-xs text-slate-500 mt-1">{t('cash.pendingTips.none')}</div>
          )}

          <div className="mt-4 text-sm font-semibold">{t('cash.pendingTips.moves')}</div>
          {moves.length === 0 ? (
            <div className="text-xs text-slate-500 py-2">{t('cash.pendingTips.noMoves')}</div>
          ) : (
            <div className="mt-1 max-h-56 overflow-y-auto">
              {moves.slice(0, 10).map((m: any, i: number) => (
                <div key={m.id ?? i} className="flex justify-between py-1.5 border-b border-slate-700 last:border-0 text-sm">
                  <div>
                    <div>{kindLabel(m.kind)}</div>
                    <div className="text-xs text-slate-400">
                      {formatLocal(m.created_at, { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })}
                      {m.note ? ` · ${m.note}` : ''}
                    </div>
                  </div>
                  <span className={`font-mono font-bold ${m.amount_cents > 0 ? 'text-amber-400' : 'text-emerald-400'}`}>
                    {m.amount_cents > 0 ? '+' : '-'}{cents(Math.abs(m.amount_cents))}
                  </span>
                </div>
              ))}
            </div>
          )}

          {balance > 0 && (
            <div className="mt-4 pt-4 border-t border-slate-700">
              <div className="text-sm font-semibold">{t('cash.pendingTips.payTitle')}</div>
              <p className="text-xs text-slate-400 mb-2">{t('cash.pendingTips.payHelp')}</p>
              <div className="grid grid-cols-2 gap-3 mb-3">
                <div>
                  <label className="text-xs text-slate-400 block mb-1">{t('cash.pendingTips.amount')}</label>
                  <input type="number" step="0.01" value={amount} onChange={e => setAmount(e.target.value)}
                    className="w-full bg-slate-700 border border-slate-600 rounded-lg px-3 py-2 font-mono"
                    placeholder="0.00" />
                </div>
                <div>
                  <label className="text-xs text-slate-400 block mb-1">{t('cash.pendingTips.note')}</label>
                  <input value={note} onChange={e => setNote(e.target.value)} maxLength={500}
                    className="w-full bg-slate-700 border border-slate-600 rounded-lg px-3 py-2"
                    placeholder={t('cash.pendingTips.notePlaceholder')} />
                </div>
              </div>
              <fieldset className="mb-3">
                <legend className="text-xs text-slate-400 mb-1">{t('cash.pendingTips.source')}</legend>
                <label className={`flex items-start gap-2 py-1 ${registerOpen ? 'cursor-pointer' : 'opacity-50 cursor-not-allowed'}`}>
                  <input type="radio" name="tip-debt-source" className="mt-1" disabled={!registerOpen}
                    checked={chosen === 'DRAWER'} onChange={() => setSource('DRAWER')} />
                  <span>
                    <span className="text-sm">{t('cash.pendingTips.sourceDrawer')}</span>
                    <span className="block text-xs text-slate-400">
                      {registerOpen ? t('cash.pendingTips.sourceDrawerHelp') : t('cash.pendingTips.sourceDrawerClosed')}
                    </span>
                  </span>
                </label>
                <label className="flex items-start gap-2 py-1 cursor-pointer">
                  <input type="radio" name="tip-debt-source" className="mt-1"
                    checked={chosen === 'OUTSIDE'} onChange={() => setSource('OUTSIDE')} />
                  <span className="text-sm">{t('cash.pendingTips.sourceOutside')}</span>
                </label>
              </fieldset>
              <button onClick={handleStart} disabled={saving || !chosen}
                className="w-full py-2 bg-amber-700 hover:bg-amber-600 rounded-xl font-bold disabled:opacity-50">
                {t('cash.pendingTips.pay')}
              </button>
            </div>
          )}
        </>
      )}
      {pinOpen && (
        <ManagerPinDialog action={t('cash.pendingTips.payTitle')} onConfirm={handlePay} onCancel={() => setPinOpen(false)} />
      )}
    </div>
  )
}
