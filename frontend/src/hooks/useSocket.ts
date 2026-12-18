import React, { createContext, useContext, useEffect, useRef } from 'react'
import { io, Socket } from 'socket.io-client'
import toast from 'react-hot-toast'
import { useAuthStore } from '../stores/authStore'
import { useFloorStore } from '../stores/floorStore'
import { useQueryClient } from '@tanstack/react-query'
import client from '../api/client'

const SocketContext = createContext<Socket | null>(null)

export function SocketProvider({ children }: { children: React.ReactNode }) {
  const socketRef = useRef<Socket | null>(null)
  const user = useAuthStore((s) => s.user)
  const accessToken = useAuthStore((s) => s.accessToken)
  const setResources = useFloorStore((s) => s.setResources)
  const qc = useQueryClient()

  useEffect(() => {
    if (!user) return

    const socket = io('/', { transports: ['websocket', 'polling'] })
    socketRef.current = socket

    const joinRooms = () => {
      socket.emit('join', { room: 'floor' })
      if (user.role === 'KITCHEN_STAFF' || user.role === 'MANAGER' || user.role === 'ADMIN') {
        socket.emit('join', { room: 'kitchen' })
      }
      if (user.role === 'BAR_STAFF' || user.role === 'MANAGER' || user.role === 'ADMIN') {
        socket.emit('join', { room: 'bar' })
      }
      // Manager room requires a token for authorization
      if (user.role === 'MANAGER' || user.role === 'ADMIN') {
        socket.emit('join', { room: 'manager', token: accessToken })
      }
    }

    const refreshAll = () => {
      client.get('/resources').then((r) => {
        setResources(r.data)
        qc.setQueryData(['resources'], r.data)
      }).catch(() => {
        // Keep the last known floor on screen. Dropping to an empty map here
        // was how an in-progress ticket appeared to "vanish" on a blip.
      })
      qc.invalidateQueries({ queryKey: ['tickets-reopened'] })
      qc.invalidateQueries({ queryKey: ['tickets-pending-payment'] })
      qc.invalidateQueries({ queryKey: ['waiting-list'] })
    }

    socket.on('connect', () => {
      joinRooms()
      // Refresh all data on every (re)connect — events missed during a disconnect
      // (e.g. iOS backgrounding) are never replayed, so we need to re-sync.
      refreshAll()
      qc.invalidateQueries({ queryKey: ['kitchen-queue'] })
      qc.invalidateQueries({ queryKey: ['bar-queue'] })
      qc.invalidateQueries({ queryKey: ['queue-counts'] })
    })

    socket.on('floor:update', () => {
      client.get('/resources').then((r) => {
        setResources(r.data)
        qc.setQueryData(['resources'], r.data)
      }).catch(() => {
        // Event received but the refetch failed: the socket will fire again and
        // 'connect' re-syncs, so hold the current floor instead of clearing it.
      })
      qc.invalidateQueries({ queryKey: ['tickets-reopened'] })
      qc.invalidateQueries({ queryKey: ['tickets-pending-payment'] })
      // A close frees a table: refresh the weekly-goal screen if it is open.
      qc.invalidateQueries({ queryKey: ['team-bonus'] })
    })

    // Waiting list updated by any user action
    socket.on('waiting:update', () => {
      qc.invalidateQueries({ queryKey: ['waiting-list'] })
    })

    // Kitchen and bar queue events — handled globally so queue pages
    // receive updates even when their local socket ref is stale.
    socket.on('kitchen:update', () => {
      qc.invalidateQueries({ queryKey: ['kitchen-queue'] })
      qc.invalidateQueries({ queryKey: ['queue-counts'] })
    })
    socket.on('kitchen:item_update', () => {
      qc.invalidateQueries({ queryKey: ['kitchen-queue'] })
      qc.invalidateQueries({ queryKey: ['queue-counts'] })
    })
    socket.on('bar:update', () => {
      qc.invalidateQueries({ queryKey: ['bar-queue'] })
      qc.invalidateQueries({ queryKey: ['queue-counts'] })
    })
    socket.on('bar:item_update', () => {
      qc.invalidateQueries({ queryKey: ['bar-queue'] })
      qc.invalidateQueries({ queryKey: ['queue-counts'] })
    })

    // Print failure notifications — managers/admins only
    socket.on('print:failed', (payload: { job_id: string; ticket_id?: string; type: string; error: string }) => {
      if (user.role === 'MANAGER' || user.role === 'ADMIN') {
        const label = payload.type === 'CHIT' ? 'Comanda' : 'Recibo'
        toast.error(`⚠️ ${label} no impreso — ${payload.error}`, {
          id:       payload.job_id,
          duration: 10_000,
        })
      }
    })

    // Ticket changed (item added/voided, promo decided, timer stopped, etc.)
    // Invalidate the specific ticket query so TicketPage gets fresh data including
    // available_promotions. The room join happens inside TicketPage.
    socket.on('ticket:updated', ({ ticket_id }: { ticket_id: string }) => {
      qc.invalidateQueries({ queryKey: ['ticket', ticket_id] })
    })

    // Settings changed — invalidate the relevant setting query on all clients
    socket.on('settings:changed', ({ key }: { key: string; value: string }) => {
      qc.invalidateQueries({ queryKey: ['settings', key] })
      // Venue name / timezone / currency / logo changed: reload it everywhere.
      if (key.startsWith('venue.')) qc.invalidateQueries({ queryKey: ['venue'] })
      // Weekly-goal settings (incl. the show/hide switch): redraw the screen.
      if (key.startsWith('team_bonus.')) qc.invalidateQueries({ queryKey: ['team-bonus'] })
    })

    return () => {
      socket.disconnect()
      socketRef.current = null
    }
  }, [user])

  return React.createElement(SocketContext.Provider, { value: socketRef.current }, children)
}

export function useSocket() {
  return useContext(SocketContext)
}
