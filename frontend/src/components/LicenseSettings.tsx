import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import toast from 'react-hot-toast'
import client from '../api/client'

export interface LicenseStatus {
  stage: 'ok' | 'warning' | 'activation' | 'grace' | 'read_only' | 'locked'
  days_left: number | null
  bar_name: string | null
  clock_behind: boolean
  perpetual: boolean
  install_id?: string
  paid_until?: string | null
  license_id?: string
}

/** Shared license status query: every 5 minutes, only while logged in. */
export function useLicense(enabled: boolean) {
  return useQuery<LicenseStatus>({
    queryKey: ['license'],
    queryFn: () => client.get('/license').then(r => r.data),
    refetchInterval: 5 * 60_000,
    enabled,
  })
}

/** Textarea + "Aplicar código" (owner only; used here and on the lock screen). */
export function LicensePasteBox() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const apply = async () => {
    if (!code.trim()) return
    setBusy(true)
    try {
      await client.post('/license', { code })
      toast.success(t('license.applied'))
      setCode('')
      await qc.invalidateQueries({ queryKey: ['license'] })
    } catch (e: any) {
      toast.error(e.response?.data?.message || t('license.applyError'))
    } finally { setBusy(false) }
  }
  return (
    <div className="mt-4">
      <label className="text-xs text-slate-400 block mb-1">{t('license.pasteLabel')}</label>
      <textarea value={code} onChange={e => setCode(e.target.value)} rows={4}
        className="w-full bg-slate-900 border border-slate-600 rounded-lg p-2 font-mono text-xs break-all" />
      <button onClick={apply} disabled={busy || !code.trim()}
        className="mt-2 w-full bg-sky-600 hover:bg-sky-500 disabled:opacity-50 rounded-lg py-2.5 font-semibold">
        {t('license.apply')}
      </button>
    </div>
  )
}

/** Downloads the zip of the bar's data (owner only). */
export function LicenseDownloadButton() {
  const { t } = useTranslation()
  const [busy, setBusy] = useState(false)
  const download = async () => {
    setBusy(true)
    try {
      const r = await client.get('/license/export', { responseType: 'blob' })
      const cd: string = r.headers['content-disposition'] || ''
      const name = /filename="?([^";]+)"?/.exec(cd)?.[1] || 'licencia-datos.zip'
      const url = URL.createObjectURL(r.data)
      const a = document.createElement('a')
      a.href = url; a.download = name
      document.body.appendChild(a); a.click(); a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 10_000)
    } catch (e: any) {
      // A blob error body is not parsed JSON: use our own text.
      toast.error(e.response?.data instanceof Blob ? t('license.downloadError') : (e.response?.data?.message || t('license.downloadError')))
    } finally { setBusy(false) }
  }
  return (
    <button onClick={download} disabled={busy}
      className="mt-3 w-full bg-slate-700 hover:bg-slate-600 disabled:opacity-50 rounded-lg py-2.5 font-semibold">
      ⬇ {t('license.download')}
    </button>
  )
}

export function InstallId({ id }: { id: string }) {
  const { t } = useTranslation()
  const copy = async () => {
    try { await navigator.clipboard.writeText(id); toast.success(t('license.copied')) } catch {}
  }
  return (
    <div className="flex items-center gap-2">
      <code className="flex-1 min-w-0 break-all text-xs bg-slate-900 rounded px-2 py-1">{id}</code>
      <button onClick={copy} className="text-xs bg-slate-700 hover:bg-slate-600 px-2 py-1 rounded">{t('license.copy')}</button>
    </div>
  )
}

/** Configuración → Licencia (owner only). */
export function LicenseSettings() {
  const { t } = useTranslation()
  const { data: lic } = useLicense(true)
  return (
    <div id="licencia" className="bg-slate-800 rounded-2xl p-5 border border-slate-700 mb-4 scroll-mt-4">
      <div className="font-semibold mb-3">🔑 {t('license.title')}</div>
      {lic && (
        <>
          <dl className="text-sm space-y-2">
            {lic.bar_name && <div className="flex justify-between gap-2"><dt className="text-slate-400">{t('license.barName')}</dt><dd>{lic.bar_name}</dd></div>}
            <div className="flex justify-between gap-2">
              <dt className="text-slate-400">{t('license.stage')}</dt>
              <dd>{t(`license.stageNames.${lic.stage}`)}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-400">{t('license.paidUntil')}</dt>
              <dd>{lic.paid_until || t('license.noExpiry')}</dd>
            </div>
          </dl>
          {lic.install_id && (
            <div className="mt-3">
              <div className="text-xs text-slate-400 mb-1">{t('license.installId')}</div>
              <InstallId id={lic.install_id} />
            </div>
          )}
        </>
      )}
      <LicensePasteBox />
      <LicenseDownloadButton />
    </div>
  )
}
