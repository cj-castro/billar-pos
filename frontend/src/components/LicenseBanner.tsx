import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useAuthStore } from '../stores/authStore'
import { useLicense } from './LicenseSettings'

/**
 * One strip right under the fixed top bar. Owner sees warning/activation;
 * everybody sees grace/read-only. In flow: the negative bottom margin cancels
 * the page's own 53 px top-bar spacer so content starts right below the banner.
 */
export default function LicenseBanner() {
  const { t } = useTranslation()
  const user = useAuthStore(s => s.user)
  const { data: lic } = useLicense(!!user)
  if (!user || !lic) return null
  const isOwner = user.role === 'ADMIN'
  const { stage, days_left: n } = lic
  const key = ({ warning: 'bannerWarning', activation: 'bannerActivation', grace: 'bannerGrace', read_only: 'bannerReadOnly' } as Record<string, string>)[stage]
  const show = key && (isOwner || stage === 'grace' || stage === 'read_only')
  if (!show && !(lic.clock_behind && isOwner)) return null
  const red = stage === 'grace' || stage === 'read_only'
  return (
    <div className="relative z-40 pt-[53px] -mb-[53px]">
      {show && (
        <div className={`px-4 py-2 text-sm font-semibold flex flex-wrap items-center gap-x-3 ${red ? 'bg-red-700 text-white' : 'bg-amber-400 text-slate-900'}`}>
          <span>{t(`license.${key}`, { count: n ?? 0 })}</span>
          {isOwner && <Link to="/manager/settings#licencia" className="underline">{t('license.bannerLink')}</Link>}
        </div>
      )}
      {lic.clock_behind && isOwner && (
        <div className="px-4 py-1.5 text-xs font-semibold bg-amber-400 text-slate-900">⚠ {t('license.clockBehind')}</div>
      )}
    </div>
  )
}
