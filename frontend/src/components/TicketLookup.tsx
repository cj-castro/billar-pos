import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import client from '../api/client'
import { formatMXN } from '../utils/money'
import { formatLocal } from '../utils/venue'
import EditPaymentModal from './EditPaymentModal'
import { useEditPaymentTicket } from '../hooks/useEditPaymentTicket'

const cents = formatMXN

interface LookupRow {
  id: string
  code: string
  status: string
  resource_code: string | null
  customer_name: string | null
  opened_at: string | null
  closed_at: string | null
  total_cents: number | null
  payment_type: string | null
  payment_type_2: string | null
  tip_cents: number | null
  edited_after_close: boolean
  in_current_session: boolean
  can_edit_payment: boolean
}

// Same rule as the backend: strip '#' and spaces, uppercase, exactly 6 of 0-9A-F.
const normalize = (raw: string) => raw.replace(/[#\s]/g, '').toUpperCase()
const isValid = (code: string) => /^[0-9A-F]{6}$/.test(code)

export default function TicketLookup() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const qc = useQueryClient()

  const [input, setInput] = useState('')
  const [rows, setRows] = useState<LookupRow[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [lastCode, setLastCode] = useState('')
  const edit = useEditPaymentTicket(t('ticketLookup.loadTicketFailed'))

  const search = async (raw: string) => {
    const code = normalize(raw)
    if (!isValid(code)) {
      setRows(null)
      setError(t('ticketLookup.invalid'))
      return
    }
    setError(null)
    setLoading(true)
    try {
      const res = await client.get('/tickets/lookup', { params: { code } })
      setLastCode(code)
      setRows(res.data || [])
    } catch (err: any) {
      setRows(null)
      setError(err.response?.data?.message || t('ticketLookup.loadFailed'))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="bg-slate-800 rounded-2xl p-4 mb-4 border border-slate-700">
      <h2 className="text-sm font-bold mb-2">🔎 {t('ticketLookup.title')}</h2>
      <form
        className="flex gap-2"
        onSubmit={e => { e.preventDefault(); search(input) }}
      >
        <input
          value={input}
          onChange={e => setInput(e.target.value)}
          maxLength={10}
          autoCapitalize="characters"
          autoComplete="off"
          placeholder={t('ticketLookup.placeholder')}
          className="flex-1 bg-slate-700 border border-slate-600 rounded-lg px-3 py-2 font-mono tracking-widest uppercase"
        />
        <button
          type="submit"
          disabled={loading}
          className="bg-sky-600 hover:bg-sky-500 px-4 py-2 rounded-lg font-semibold text-sm disabled:opacity-50"
        >
          {t('ticketLookup.search')}
        </button>
      </form>

      {error && <div className="text-red-400 text-sm mt-2">⚠️ {error}</div>}
      {rows && rows.length === 0 && (
        <div className="text-slate-400 text-sm mt-3">{t('ticketLookup.none')}</div>
      )}

      {rows && rows.length > 0 && (
        <div className="space-y-2 mt-3">
          {rows.map(r => (
            <div key={r.id} className="bg-slate-900 rounded-xl px-3 py-2 border border-slate-700">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="font-semibold text-sm flex items-center gap-2 flex-wrap">
                    <span className="font-mono text-sky-300">#{r.code}</span>
                    <span className="text-xs text-slate-400">{r.status}</span>
                    {r.customer_name && <span className="truncate">{r.customer_name}</span>}
                    {r.edited_after_close && (
                      <span className="text-xs text-amber-300">{t('ticketLookup.edited')}</span>
                    )}
                  </div>
                  <div className="text-xs text-slate-400 mt-0.5">
                    {r.resource_code || '—'}
                    {r.payment_type ? ` · ${r.payment_type}${r.payment_type_2 ? ` + ${r.payment_type_2}` : ''}` : ''}
                    {r.closed_at ? ` · ${formatLocal(r.closed_at)}` : ''}
                  </div>
                </div>
                {r.total_cents != null && (
                  <div className="font-bold text-green-400 text-sm whitespace-nowrap">{cents(r.total_cents)}</div>
                )}
              </div>
              <div className="flex items-center gap-2 mt-2 flex-wrap">
                <button
                  onClick={() => navigate(`/ticket/${r.id}`)}
                  className="text-xs bg-slate-600 hover:bg-slate-500 px-3 py-1.5 rounded-lg font-semibold"
                >
                  {t('ticketLookup.open')}
                </button>
                {r.can_edit_payment ? (
                  <button
                    onClick={() => edit.start(r.id)}
                    disabled={edit.loadingId === r.id}
                    className="text-xs bg-amber-700 hover:bg-amber-600 px-3 py-1.5 rounded-lg font-semibold disabled:opacity-50"
                  >
                    {t('ticketLookup.editPayment')}
                  </button>
                ) : r.status === 'CLOSED' ? (
                  <span className="text-xs text-slate-400">{t('ticketLookup.ownerOnly')}</span>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      )}

      {edit.ticket && (
        <EditPaymentModal
          ticket={edit.ticket}
          onClose={() => edit.close()}
          onSaved={() => {
            qc.invalidateQueries({ queryKey: ['cash-tickets'] })
            search(lastCode)
          }}
        />
      )}
    </div>
  )
}
