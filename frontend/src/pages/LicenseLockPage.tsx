import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import client from '../api/client'
import { useAuthStore } from '../stores/authStore'
import { InstallId, LicenseDownloadButton, LicensePasteBox, useLicense } from '../components/LicenseSettings'

export default function LicenseLockPage() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { user, logout } = useAuthStore()
  const { data: lic } = useLicense(!!user)
  const isOwner = user?.role === 'ADMIN'
  const handleLogout = async () => {
    try { await client.post('/auth/logout') } catch {}
    logout()
    navigate('/login')
  }
  return (
    <div className="min-h-screen bg-slate-950 text-white flex items-center justify-center p-6">
      <div className="w-full max-w-md bg-slate-800 rounded-2xl p-6 border border-red-700">
        {lic?.bar_name && <div className="text-sm text-slate-400">{lic.bar_name}</div>}
        <h1 className="text-2xl font-bold text-red-400 mb-3">🔒 {t('license.expired')}</h1>
        {isOwner ? (
          <>
            <p className="text-sm text-slate-300 mb-4">{t('license.lockHelp')}</p>
            {lic?.install_id && (
              <div>
                <div className="text-xs text-slate-400 mb-1">{t('license.installId')}</div>
                <InstallId id={lic.install_id} />
              </div>
            )}
            <LicensePasteBox />
            <LicenseDownloadButton />
          </>
        ) : (
          <p className="text-lg text-slate-200">{t('license.askOwner')}</p>
        )}
        <button onClick={handleLogout} className="mt-5 w-full text-sm text-slate-400 hover:text-white underline">
          {t('license.logout')}
        </button>
      </div>
    </div>
  )
}
