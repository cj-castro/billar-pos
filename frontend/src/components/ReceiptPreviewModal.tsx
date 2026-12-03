import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import client from '../api/client'
import { useReceiptPreviewStore } from '../stores/receiptPreviewStore'
import { useEscKey } from '../hooks/useEscKey'
import { venueLogo } from '../utils/venue'

interface PreviewLine {
  text: string
  bold: boolean
  double: boolean
  align: 'left' | 'center' | 'right'
}

interface Preview {
  width: number
  lines: PreviewLine[]
}

/** The receipt exactly as the 58 mm printer would print it (32 columns). */
export default function ReceiptPreviewModal() {
  const target = useReceiptPreviewStore((s) => s.open)
  const close = useReceiptPreviewStore((s) => s.close)
  const { t } = useTranslation()
  useEscKey(close, !!target)

  const { data, isLoading, isError } = useQuery<Preview>({
    queryKey: ['receipt-preview', target?.ticketId, target?.unpaid, target?.reprint],
    queryFn: () =>
      client
        .get(`/tickets/${target!.ticketId}/receipt-preview`, {
          params: { unpaid: target!.unpaid, reprint: target!.reprint },
        })
        .then((r) => r.data),
    enabled: !!target,
    gcTime: 0,
  })

  if (!target) return null
  const width = data?.width ?? 32

  return (
    <div
      className="fixed inset-0 z-[100] bg-black/70 flex items-center justify-center p-4"
      onClick={close}
      role="dialog"
      aria-modal="true"
      aria-label={t('receiptPreview.title')}
    >
      <div
        className="bg-slate-800 rounded-2xl p-4 max-h-full w-full max-w-md flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="font-bold mb-3">{t('receiptPreview.title')}</div>
        <div className="overflow-y-auto flex-1 flex justify-center">
          {isLoading && <div className="text-slate-300 py-8">…</div>}
          {isError && <div className="text-red-400 py-8">{t('receiptPreview.loadFailed')}</div>}
          {data && (
            <div
              className="bg-white text-black shadow-lg px-3 py-4 h-fit"
              style={{ fontFamily: 'ui-monospace, Menlo, Consolas, monospace', fontSize: 14, lineHeight: 1.25 }}
            >
              <img src={venueLogo()} alt="" className="mx-auto mb-2 max-h-20 object-contain" />
              <div style={{ width: `${width}ch` }}>
                {data.lines.map((l, i) => (
                  <div
                    key={i}
                    style={{
                      whiteSpace: 'pre',
                      textAlign: l.align,
                      fontWeight: l.bold ? 700 : 400,
                      ...(l.double ? { fontSize: '200%', lineHeight: 1.25 } : { minHeight: '1.25em' }),
                    }}
                  >
                    {l.text}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
        <button
          onClick={close}
          className="mt-3 w-full py-3 rounded-xl bg-sky-600 hover:bg-sky-500 font-bold"
        >
          {t('receiptPreview.close')}
        </button>
      </div>
    </div>
  )
}
