import { create } from 'zustand'

export interface ReceiptPreviewTarget {
  ticketId: string
  unpaid: boolean
  reprint: boolean
}

interface ReceiptPreviewState {
  open: ReceiptPreviewTarget | null
  show: (ticketId: string, opts?: { unpaid?: boolean; reprint?: boolean }) => void
  close: () => void
}

export const useReceiptPreviewStore = create<ReceiptPreviewState>((set) => ({
  open: null,
  show: (ticketId, opts = {}) =>
    set({ open: { ticketId, unpaid: !!opts.unpaid, reprint: !!opts.reprint } }),
  close: () => set({ open: null }),
}))
