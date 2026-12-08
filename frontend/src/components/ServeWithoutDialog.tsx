import { useTranslation } from 'react-i18next'
import { useEscKey } from '../hooks/useEscKey'

export interface ServeWithoutOffer {
  inventory_item_id: string
  name: string
  available: number
}

interface Props {
  /** Ingredients that ran out and can be left out (from the 422 can_serve_without). */
  items: ServeWithoutOffer[]
  /** The dish being added, shown under the question so the waiter knows which one. */
  dishName?: string
  /** True while the resend is in flight: the confirm button stays disabled (no double line). */
  busy: boolean
  onConfirm: () => void
  onCancel: () => void
}

/**
 * Servir sin: "Se acabó: Cebolla, Tomate. Pregunta al cliente."
 * Stacks above AddItemModal (z-[60]); bottom sheet on phones like the modal itself.
 */
export default function ServeWithoutDialog({ items, dishName, busy, onConfirm, onCancel }: Props) {
  const { t } = useTranslation()
  useEscKey(onCancel, !busy)

  const names = items.map(i => i.name).join(', ')
  const allGone = items.every(i => Number(i.available) === 0)
  const title = allGone
    ? t('serveWithout.soldOut', { names })
    : t('serveWithout.notEnough', { names })

  return (
    <div className="fixed inset-0 bg-black/70 flex items-end sm:items-center justify-center z-[70] p-2 sm:p-4"
      role="dialog" aria-modal="true" aria-labelledby="serve-without-title">
      <div className="bg-slate-800 rounded-2xl w-full max-w-sm shadow-2xl border border-amber-700 p-4">
        <h3 id="serve-without-title" className="font-bold text-lg text-amber-300">{title}</h3>
        {dishName && <div className="text-sm text-slate-400 mt-1">{dishName}</div>}
        <p className="mt-3 text-base">{t('serveWithout.ask')}</p>
        <div className="mt-4 flex flex-col gap-2">
          <button onClick={onConfirm} disabled={busy}
            className="w-full min-h-[44px] py-3 bg-green-600 hover:bg-green-500 rounded-xl font-bold disabled:opacity-50 disabled:cursor-not-allowed">
            {t('serveWithout.confirm')}
          </button>
          <button onClick={onCancel} disabled={busy}
            className="w-full min-h-[44px] py-3 bg-slate-700 hover:bg-slate-600 rounded-xl font-semibold disabled:opacity-50 disabled:cursor-not-allowed">
            {t('serveWithout.cancel')}
          </button>
        </div>
      </div>
    </div>
  )
}
