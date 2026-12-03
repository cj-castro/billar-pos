import { useState } from 'react'
import toast from 'react-hot-toast'
import client from '../api/client'

/**
 * Loads the FULL ticket (GET /tickets/:id) before the payment editor opens.
 * List and search rows lack fields the editor needs (tip source, tendered
 * amounts, and in blind mode total and payment type).
 */
export function useEditPaymentTicket(errorMessage: string) {
  const [ticket, setTicket] = useState<any | null>(null)
  const [loadingId, setLoadingId] = useState<string | null>(null)

  const start = async (id: string) => {
    setLoadingId(id)
    try {
      const res = await client.get(`/tickets/${id}`)
      setTicket(res.data)
    } catch (err: any) {
      toast.error(err.response?.data?.message || errorMessage)
    } finally {
      setLoadingId(null)
    }
  }

  return { ticket, loadingId, start, close: () => setTicket(null) }
}
