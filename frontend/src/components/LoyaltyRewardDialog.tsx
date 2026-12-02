import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import client from '../api/client'

type Lookup = {
  customer_name?: string | null
  reward_title?: string | null
  available: boolean
  refusal?: { code: string; message: string } | null
  link?: { summary?: string } | null
}
type OfflineReward = { reward_id: string; title: string; summary?: string }

/**
 * Manager PIN dialog for a frequenteasy reward ("Recompensa").
 * Step 1: 6-digit PIN -> Buscar. Step 2: card with Aplicar / Cancelar, or the refusal.
 * If frequenteasy does not answer: pick a linked reward and "Aplicar sin confirmar".
 */
export default function LoyaltyRewardDialog({ ticketId, onClose }: { ticketId: string; onClose: () => void }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [pin, setPin] = useState('')
  // The PIN the lookup (and so the card or the offline picker) was made with.
  const [lookedUpPin, setLookedUpPin] = useState('')
  const [busy, setBusy] = useState(false)
  const [found, setFound] = useState<Lookup | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [offline, setOffline] = useState<OfflineReward[] | null>(null)
  const [offlineId, setOfflineId] = useState('')

  const pinOk = /^\d{6}$/.test(pin)

  const clearResult = () => { setFound(null); setError(null); setOffline(null); setOfflineId(''); setLookedUpPin('') }
  const reset = () => { clearResult(); setPin('') }

  const search = async () => {
    if (!pinOk || busy) return
    const sentPin = pin
    setBusy(true); setError(null); setFound(null); setOffline(null)
    try {
      const r = await client.post(`/tickets/${ticketId}/loyalty/lookup`, { pin: sentPin })
      setLookedUpPin(sentPin)
      setFound(r.data)
    } catch (err: any) {
      const d = err.response?.data
      if (d?.error === 'FRECUENTEASY_NO_RESPONDE' && Array.isArray(d.offline_rewards)) {
        setLookedUpPin(sentPin)
        setOffline(d.offline_rewards)
        setError(t('loyaltyTicket.noResponse'))
      } else {
        setError(d?.message || t('loyaltyTicket.lookupFailed'))
      }
    } finally { setBusy(false) }
  }

  const apply = async (body: Record<string, unknown>) => {
    if (busy) return
    setBusy(true)
    try {
      const r = await client.post(`/tickets/${ticketId}/loyalty`, body)
      qc.setQueryData(['ticket', ticketId], r.data)
      qc.invalidateQueries({ queryKey: ['ticket', ticketId] })
      qc.invalidateQueries({ queryKey: ['resources'] })
      toast.success(t('loyaltyTicket.applied'))
      onClose()
    } catch (err: any) {
      setError(err.response?.data?.message || t('loyaltyTicket.applyFailed'))
      setFound(null)
    } finally { setBusy(false) }
  }

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-[80] p-4">
      <div className="bg-slate-800 rounded-2xl w-full max-w-sm border border-slate-600 p-5 space-y-3">
        <h2 className="font-bold text-lg">🎁 {t('loyaltyTicket.title')}</h2>

        {!found && !offline && (
          <>
            <label className="block text-sm text-slate-300">{t('loyaltyTicket.pinLabel')}</label>
            <input
              autoFocus
              value={pin}
              inputMode="numeric"
              pattern="[0-9]*"
              maxLength={6}
              autoComplete="off"
              disabled={busy}
              onChange={e => { setPin(e.target.value.replace(/\D/g, '').slice(0, 6)); clearResult() }}
              onKeyDown={e => { if (e.key === 'Enter') search() }}
              className="w-full bg-slate-700 rounded-lg px-3 py-3 text-2xl text-center font-mono tracking-[0.4em]"
              placeholder="••••••"
            />
          </>
        )}

        {found && (
          <div className="bg-slate-900 rounded-xl p-3 space-y-1">
            <div className="font-semibold">
              {found.customer_name} · {found.reward_title}
            </div>
            {found.link?.summary && <div className="text-xs text-slate-400">{found.link.summary}</div>}
            {!found.available && (
              <div className="text-sm text-red-300 bg-red-900/30 border border-red-700 rounded-lg px-3 py-2 mt-2">
                {found.refusal?.message || t('loyaltyTicket.lookupFailed')}
              </div>
            )}
          </div>
        )}

        {offline && (
          <div className="space-y-2">
            {offline.length === 0 ? (
              <p className="text-sm text-slate-400">{t('loyaltyTicket.noLinked')}</p>
            ) : (
              <>
                <p className="text-xs text-slate-400">{t('loyaltyTicket.pickReward')}</p>
                <div className="grid gap-1.5">
                  {offline.map(o => (
                    <button key={o.reward_id} type="button" onClick={() => setOfflineId(o.reward_id)}
                      className={`text-left px-3 py-2 rounded-lg border text-sm ${offlineId === o.reward_id
                        ? 'bg-sky-900/60 border-sky-500 font-semibold'
                        : 'bg-slate-700/60 border-slate-600 hover:border-slate-400'}`}>
                      {o.title}{o.summary ? ` · ${o.summary}` : ''}
                    </button>
                  ))}
                </div>
              </>
            )}
          </div>
        )}

        {error && !found && (
          <div className="text-sm text-red-300 bg-red-900/30 border border-red-700 rounded-lg px-3 py-2">{error}</div>
        )}

        <div className="flex gap-3 pt-1">
          <button onClick={found || offline ? reset : onClose}
            className="flex-1 py-2 bg-slate-700 hover:bg-slate-600 rounded-xl text-sm font-bold">
            {t('loyaltyTicket.cancel')}
          </button>
          {found ? (
            found.available && (
              <button onClick={() => apply({ pin: lookedUpPin })} disabled={busy}
                className="flex-1 py-2 bg-green-600 hover:bg-green-500 rounded-xl text-sm font-bold disabled:opacity-40">
                {busy ? '⏳' : t('loyaltyTicket.apply')}
              </button>
            )
          ) : offline ? (
            <button onClick={() => apply({ pin: lookedUpPin, reward_id: offlineId, offline: true })}
              disabled={busy || !offlineId}
              className="flex-1 py-2 bg-amber-600 hover:bg-amber-500 rounded-xl text-sm font-bold disabled:opacity-40">
              {busy ? '⏳' : t('loyaltyTicket.applyUnconfirmed')}
            </button>
          ) : (
            <button onClick={search} disabled={!pinOk || busy}
              className="flex-1 py-2 bg-sky-600 hover:bg-sky-500 rounded-xl text-sm font-bold disabled:opacity-40">
              {busy ? '⏳' : t('loyaltyTicket.search')}
            </button>
          )}
        </div>
      </div>
    </div>
  )
}
