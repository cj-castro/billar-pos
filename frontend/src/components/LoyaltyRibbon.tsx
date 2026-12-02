import { useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import client from '../api/client'
import { useAuthStore } from '../stores/authStore'

interface Notices {
  unlinked: { reward_id: string; title: string }[]
  renamed: { reward_id: string; old: string; new: string }[]
  gone: { reward_id: string; title: string }[]
  count: number
  checked_at: string | null
}

const HIDE_KEY = 'loyaltyRibbonHidden'

/**
 * The frequenteasy strip under the top bar, for managers and the owner, while a
 * reward is new and not linked, was renamed, or no longer exists. The backend
 * reads its hourly copy (no live call). The owner always sees it and gets
 * "Revisar"; a manager can hide it for this session until the notices change.
 * Returns null when there is nothing to show (TopBanners stacks it).
 */
export function useLoyaltyRibbon(): ReactNode {
  const { t } = useTranslation()
  const user = useAuthStore(s => s.user)
  const staff = !!user && (user.role === 'MANAGER' || user.role === 'ADMIN')
  const { data } = useQuery<Notices>({
    queryKey: ['loyalty-notices'],
    queryFn: () => client.get('/loyalty/notices').then(r => r.data),
    enabled: staff,
    refetchInterval: 5 * 60_000,
    retry: false,
  })
  // Per user: on a shared bar PC one manager hiding it must not hide it for the next one.
  const hideKey = `${HIDE_KEY}:${user?.id ?? ''}`
  const [hidden, setHidden] = useState(() => sessionStorage.getItem(hideKey))
  if (!staff || !data || !data.count) return null
  // Any change to the notices (a new reward, a second rename) shows it again.
  const sig = JSON.stringify([data.unlinked, data.renamed, data.gone])
  const isOwner = user!.role === 'ADMIN'
  if (!isOwner && hidden === sig) return null

  const parts = [
    data.unlinked.length ? t('loyaltyRibbon.unlinked', { count: data.unlinked.length }) : null,
    data.renamed.length ? t('loyaltyRibbon.renamed', { count: data.renamed.length }) : null,
    data.gone.length ? t('loyaltyRibbon.gone', { count: data.gone.length }) : null,
  ].filter(Boolean)
  const hide = () => { sessionStorage.setItem(hideKey, sig); setHidden(sig) }

  return (
    <div className="px-4 py-2 text-sm font-semibold flex flex-wrap items-center gap-x-3 gap-y-1 bg-emerald-800 text-white">
      <span>🎁 frequenteasy: {parts.join(' · ')}</span>
      {isOwner ? (
        <Link to="/manager/settings#lealtad" className="underline">{t('loyaltyRibbon.review')}</Link>
      ) : (
        <>
          <span className="font-normal">{t('loyaltyRibbon.tellOwner')}</span>
          <Link to="/manager/settings#lealtad" className="underline">{t('loyaltyRibbon.view')}</Link>
          <button onClick={hide} className="ml-auto underline font-normal">{t('loyaltyRibbon.hide')}</button>
        </>
      )}
    </div>
  )
}
