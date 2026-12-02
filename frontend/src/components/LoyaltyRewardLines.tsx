import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import client from '../api/client'

function cents(n: number) { return `$${(n / 100).toFixed(2)}` }

/** Reward lines for the ticket totals panel. Display only: discount_cents on the
 *  ticket already includes these discounts, so nothing here changes the total. */
export default function LoyaltyRewardLines({ ticket, canEdit }: { ticket: any; canEdit: boolean }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [busyId, setBusyId] = useState<string | null>(null)
  const [pickFor, setPickFor] = useState<string | null>(null)

  const reds: any[] = (ticket.loyalty_redemptions ?? []).filter((r: any) => r.status !== 'RELEASED')
  if (reds.length === 0) return null
  const editable = canEdit && ticket.status === 'OPEN'
  const lines: any[] = (ticket.line_items ?? []).filter((i: any) => i.status !== 'VOIDED' && i.menu_item_id)

  const run = async (id: string, fn: () => Promise<any>, ok?: string) => {
    setBusyId(id)
    try {
      const r = await fn()
      qc.setQueryData(['ticket', ticket.id], r.data)
      qc.invalidateQueries({ queryKey: ['ticket', ticket.id] })
      qc.invalidateQueries({ queryKey: ['resources'] })
      if (ok) toast.success(ok)
    } catch (err: any) {
      toast.error(err.response?.data?.message || t('loyaltyTicket.actionFailed'))
    } finally { setBusyId(null); setPickFor(null) }
  }

  const remove = (r: any) => {
    if (!confirm(t('loyaltyTicket.confirmRemove'))) return
    run(r.id, () => client.delete(`/tickets/${ticket.id}/loyalty/${r.id}`), t('loyaltyTicket.removed'))
  }
  const choose = (r: any, lineId: string) =>
    run(r.id, () => client.patch(`/tickets/${ticket.id}/loyalty/${r.id}`, { line_item_id: lineId }))

  return (
    <div className="space-y-1">
      {reds.map(r => {
        const live = r.status === 'LINKED' || r.status === 'UNCONFIRMED'
        const amount = r.kind === 'POOL' ? (r.pool_saved_cents || 0) : (r.discount_cents || 0)
        const eligibleIds: string[] = r.eligible_line_ids ?? []
        const eligibleLines = lines.filter(l => eligibleIds.includes(l.id))
        const canPick = editable && live && r.kind === 'PRODUCT' && eligibleLines.length >= 2
        return (
          <div key={r.id} className="text-sm text-green-300 bg-green-900/20 border border-green-800/60 rounded-lg px-3 py-1.5">
            <div className="flex justify-between gap-2">
              <span className="min-w-0">
                🎁 {t('loyaltyTicket.line', { name: r.customer_name, reward: r.reward_title })}
                {r.status === 'UNCONFIRMED' && (
                  <span className="ml-2 text-xs bg-amber-900/60 border border-amber-600 text-amber-200 rounded-full px-2 py-0.5">{t('loyaltyTicket.unconfirmed')}</span>
                )}
                {r.status === 'CONSUMED' && (
                  <span className="ml-2 text-xs bg-slate-700 border border-slate-500 text-slate-200 rounded-full px-2 py-0.5">{t('loyaltyTicket.consumed')}</span>
                )}
                {r.status === 'REVIEW' && (
                  <span className="ml-2 text-xs bg-red-900/60 border border-red-600 text-red-200 rounded-full px-2 py-0.5">{t('loyaltyTicket.review')}</span>
                )}
              </span>
              {r.waiting_for_item ? null : amount > 0 && (
                <span className="font-mono shrink-0">{r.kind === 'POOL' ? '' : '-'}{cents(amount)}</span>
              )}
            </div>
            {r.waiting_for_item && <div className="text-xs text-amber-300">{r.products ? t('loyaltyTicket.addProductNamed', { products: r.products }) : t('loyaltyTicket.addProduct')}</div>}
            {r.kind === 'POOL' && live && r.free_minutes ? (
              <div className="text-xs text-green-400/80">{t('loyaltyTicket.poolMinutes', { count: r.free_minutes })}</div>
            ) : null}
            {editable && live && (
              <div className="flex gap-3 pt-1 text-xs">
                {canPick && (
                  <button disabled={busyId === r.id} onClick={() => setPickFor(pickFor === r.id ? null : r.id)}
                    className="text-sky-400 hover:text-sky-300 underline">{t('loyaltyTicket.chooseUnit')}</button>
                )}
                <button disabled={busyId === r.id} onClick={() => remove(r)}
                  className="text-red-400 hover:text-red-300 underline">{t('loyaltyTicket.remove')}</button>
              </div>
            )}
            {pickFor === r.id && (
              <div className="grid gap-1 pt-1">
                {eligibleLines.map(l => (
                  <button key={l.id} disabled={busyId === r.id || l.id === r.target_line_item_id}
                    onClick={() => choose(r, l.id)}
                    className={`text-left text-xs px-2 py-1 rounded border ${l.id === r.target_line_item_id
                      ? 'border-green-500 bg-green-900/40' : 'border-slate-600 bg-slate-800 hover:border-slate-400'} text-slate-100`}>
                    {l.quantity}× {l.menu_item_name}{l.id === r.target_line_item_id ? ' ✓' : ''}
                  </button>
                ))}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}
