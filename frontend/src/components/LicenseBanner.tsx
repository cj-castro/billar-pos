import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useAuthStore } from '../stores/authStore'
import { useLicense } from './LicenseSettings'
import { useLoyaltyRibbon } from './LoyaltyRibbon'

/**
 * The strips right under the fixed top bar: the license notices, then the
 * frequenteasy ribbon. Owner sees license warning/activation; everybody sees
 * grace/read-only. In flow: the negative bottom margin cancels the page's own
 * 53 px top-bar spacer so content starts right below the strips.
 */
export default function LicenseBanner() {
  const { t } = useTranslation()
  const user = useAuthStore(s => s.user)
  const { data: lic } = useLicense(!!user)
  const ribbon = useLoyaltyRibbon()
  if (!user) return null
  const isOwner = user.role === 'ADMIN'
  const stage = lic?.stage
  const n = lic?.days_left
  const key = stage ? ({ warning: 'bannerWarning', activation: 'bannerActivation', grace: 'bannerGrace', read_only: 'bannerReadOnly' } as Record<string, string>)[stage] : undefined
  const show = !!key && (isOwner || stage === 'grace' || stage === 'read_only')
  const clock = !!lic?.clock_behind && isOwner
  if (!show && !clock && !ribbon) return null
  const red = stage === 'grace' || stage === 'read_only'
  return (
    <div className="relative z-40 pt-[53px] -mb-[53px]">
      {show && (
        <div className={`px-4 py-2 text-sm font-semibold flex flex-wrap items-center gap-x-3 ${red ? 'bg-red-700 text-white' : 'bg-amber-400 text-slate-900'}`}>
          <span>{t(`license.${key}`, { count: n ?? 0 })}</span>
          {isOwner && <Link to="/manager/settings#licencia" className="underline">{t('license.bannerLink')}</Link>}
        </div>
      )}
      {clock && (
        <div className="px-4 py-1.5 text-xs font-semibold bg-amber-400 text-slate-900">⚠ {t('license.clockBehind')}</div>
      )}
      {ribbon}
    </div>
  )
}
