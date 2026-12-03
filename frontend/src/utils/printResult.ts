import { useReceiptPreviewStore } from '../stores/receiptPreviewStore'

/**
 * In "screen" mode the server prints nothing and answers {ok: true, mode: 'screen'}.
 * Then we show the receipt on screen and return true: the caller must skip its
 * "printed" side effects (toast, markPrinted, retry storage).
 */
export function handlePrintResponse(
  data: any,
  ticketId: string,
  opts: { unpaid?: boolean; reprint?: boolean } = {},
): boolean {
  if (data?.mode !== 'screen') return false
  useReceiptPreviewStore.getState().show(ticketId, opts)
  return true
}
