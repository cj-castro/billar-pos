import NavBar from '../../components/NavBar'
import ManagerBackButton from '../../components/ManagerBackButton'
import { useTranslation } from 'react-i18next'
import { useLanguage } from '../../hooks/useLanguage'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import client from '../../api/client'
import toast from 'react-hot-toast'
import { VenueSettings } from '../../components/VenueSettings'
import { OwnerLimits } from '../../components/OwnerLimits'
import { TeamBonusSettings } from '../../components/TeamBonusSettings'
import { FixedCostsSettings } from '../../components/FixedCostsSettings'
import { LicenseSettings } from '../../components/LicenseSettings'
import { LoyaltySettings, LoyaltyRewardsReadOnly } from '../../components/LoyaltySettings'
import { useEffect } from 'react'
import { useLocation } from 'react-router-dom'
import { useAuthStore } from '../../stores/authStore'

export default function SettingsPage() {
  const { t } = useTranslation()
  const { lang, setLanguage } = useLanguage()
  const qc = useQueryClient()
  const isAdmin = useAuthStore(s => s.user)?.role === 'ADMIN'
  const { hash } = useLocation()
  // Inicio and Rentabilidad link to #costos-fijos: jump to it once it is on the page.
  useEffect(() => {
    if (hash !== '#costos-fijos' && hash !== '#licencia' && hash !== '#lealtad') return
    const id = hash.slice(1)
    const timer = setTimeout(() => document.getElementById(id)?.scrollIntoView({ behavior: 'smooth' }), 300)
    return () => clearTimeout(timer)
  }, [hash])

  const handleChange = (newLang: 'es' | 'en') => {
    setLanguage(newLang)
    toast.success(t('settings.saved'))
  }

  // KDS sound setting
  const { data: kdsSound, isLoading: kdsSoundLoading } = useQuery({
    queryKey: ['settings', 'kds_sound_enabled'],
    queryFn: () => client.get('/settings/kds_sound_enabled').then((r) => r.data.value === 'true'),
    staleTime: 30_000,
  })

  const toggleKDSSound = async () => {
    const newValue = kdsSound === false ? 'true' : 'false'
    await client.put('/settings/kds_sound_enabled', { value: newValue })
    qc.invalidateQueries({ queryKey: ['settings', 'kds_sound_enabled'] })
    toast.success(t('settings.saved'))
  }

  // Bar thermal printing — off by default; bar service is screen-only unless
  // a manager opts in here.
  const { data: printBar, isLoading: printBarLoading } = useQuery({
    queryKey: ['settings', 'print_bar_tickets'],
    queryFn: () => client.get('/settings/print_bar_tickets').then((r) => r.data.value === 'true'),
    staleTime: 30_000,
  })

  const togglePrintBar = useMutation({
    mutationFn: (next: boolean) =>
      client.patch('/settings/print_bar_tickets', { value: next ? 'true' : 'false' }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['settings', 'print_bar_tickets'] })
      toast.success(t('settings.saved'))
    },
    onError: () => toast.error('No se pudo guardar'),
  })

  // Owner only: with no printer, "Imprimir" shows the receipt on screen.
  const { data: printMode } = useQuery({
    queryKey: ['settings', 'printing.mode'],
    queryFn: () => client.get('/settings/printing.mode').then((r) => r.data.value as string),
    staleTime: 30_000,
    enabled: isAdmin,
  })

  const setPrintMode = useMutation({
    mutationFn: (next: 'printer' | 'screen') =>
      client.patch('/settings/printing.mode', { value: next }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['settings', 'printing.mode'] })
      toast.success(t('settings.saved'))
    },
    onError: () => toast.error('No se pudo guardar'),
  })

  return (
    <div className="min-h-screen bg-slate-950 text-white page-root">
      <NavBar />
      <ManagerBackButton />
      <div className="max-w-lg mx-auto p-6">
        <h1 className="text-2xl font-bold mb-6">⚙️ {t('settings.title')}</h1>
        {isAdmin && <VenueSettings />}
        {isAdmin && <OwnerLimits />}
        {isAdmin && <TeamBonusSettings />}
        {isAdmin && <FixedCostsSettings />}
        {isAdmin && <LicenseSettings />}
        {isAdmin && (
          <div className="bg-slate-800 rounded-2xl p-5 border border-slate-700 mb-4">
            <div className="font-semibold mb-1">🖨️ {t('receiptPreview.settingTitle')}</div>
            <div className="text-sm text-slate-400 mb-4">{t('receiptPreview.settingHelp')}</div>
            <div className="flex gap-3">
              {(['printer', 'screen'] as const).map((m) => (
                <button
                  key={m}
                  disabled={setPrintMode.isPending}
                  onClick={() => printMode !== m && setPrintMode.mutate(m)}
                  className={`flex-1 py-4 rounded-xl font-bold border-2 transition-all ${
                    printMode === m
                      ? 'bg-sky-600 border-sky-400 text-white'
                      : 'bg-slate-700 border-slate-600 hover:border-sky-600'
                  }`}
                >
                  {m === 'printer' ? t('receiptPreview.modePrinter') : t('receiptPreview.modeScreen')}
                </button>
              ))}
            </div>
          </div>
        )}
        {isAdmin ? <LoyaltySettings /> : <LoyaltyRewardsReadOnly />}

        <div className="bg-slate-800 rounded-2xl p-5 border border-slate-700 mb-4">
          <div className="font-semibold mb-4">🌐 {t('settings.language')}</div>
          <div className="flex gap-3">
            <button
              onClick={() => handleChange('es')}
              className={`flex-1 py-4 rounded-xl font-bold text-lg border-2 transition-all ${
                lang === 'es'
                  ? 'bg-sky-600 border-sky-400 text-white'
                  : 'bg-slate-700 border-slate-600 hover:border-sky-600'
              }`}
            >
              🇲🇽 {t('settings.spanish')}
            </button>
            <button
              onClick={() => handleChange('en')}
              className={`flex-1 py-4 rounded-xl font-bold text-lg border-2 transition-all ${
                lang === 'en'
                  ? 'bg-sky-600 border-sky-400 text-white'
                  : 'bg-slate-700 border-slate-600 hover:border-sky-600'
              }`}
            >
              🇺🇸 {t('settings.english')}
            </button>
          </div>
        </div>

        <div className="bg-slate-800 rounded-2xl p-5 border border-slate-700">
          <div className="font-semibold mb-1">🔔 Alerta sonora KDS</div>
          <div className="text-sm text-slate-400 mb-4">
            Activa o desactiva el beep de alerta en las pantallas de cocina y barra cuando hay
            pedidos en espera. El efecto es inmediato en todos los dispositivos.
          </div>
          <button
            onClick={toggleKDSSound}
            disabled={kdsSoundLoading}
            className={`w-full py-4 rounded-xl font-bold text-lg border-2 transition-all disabled:opacity-40 ${
              kdsSound !== false
                ? 'bg-green-700 border-green-500 text-white'
                : 'bg-slate-700 border-slate-600 text-slate-300'
            }`}
          >
            {kdsSound !== false ? '🔔 Sonido activo — toca para desactivar' : '🔕 Sonido desactivado — toca para activar'}
          </button>
        </div>

        <div className="bg-slate-800 rounded-2xl p-5 border border-slate-700 mt-4">
          <div className="flex items-center justify-between gap-4">
            <div className="min-w-0">
              <div className="font-semibold mb-1">🖨️ Imprimir comandas de barra</div>
              <div className="text-sm text-slate-400">
                Cuando está apagado, las comandas de barra solo aparecen en pantalla y nunca se
                envían a la impresora térmica. Cocina no se ve afectada.
              </div>
            </div>
            <button
              role="switch"
              aria-checked={printBar === true}
              aria-label="Imprimir comandas de barra"
              disabled={printBarLoading || togglePrintBar.isPending}
              onClick={() => togglePrintBar.mutate(!printBar)}
              className={`relative shrink-0 w-16 h-9 rounded-full border-2 transition-colors disabled:opacity-40 ${
                printBar === true
                  ? 'bg-green-700 border-green-500'
                  : 'bg-slate-700 border-slate-600'
              }`}
            >
              <span
                className={`absolute top-0.5 w-7 h-7 rounded-full bg-white transition-all ${
                  printBar === true ? 'left-[30px]' : 'left-0.5'
                }`}
              />
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
