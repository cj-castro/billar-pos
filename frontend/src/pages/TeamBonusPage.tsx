import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import NavBar from '../components/NavBar'
import client from '../api/client'
import { formatMXN } from '../utils/money'

/**
 * Meta de la semana: the staff's weekly team-bonus race. Every logged-in role.
 * Sales (same figure as the daily email's "Ingresos Netos", tips excluded) on
 * top, the week's tips below, and a runner heading for the goal line. All
 * amounts come from GET /team-bonus/week; the goal and rate are owner settings.
 */
export interface TeamBonusWeek {
  enabled: true
  week_start: string
  week_end: string
  configured: boolean
  sales_cents: number
  tips_cents: number
  goal_cents: number
  rate_bp: number
  staff_count: number
  remaining_cents: number
  reached: boolean
  bonus_cents: number
  per_person_cents: number
  runner: 'horse' | 'car'
  start_date: string | null
  practice: boolean
}

const FINISH = 78           // % of the track where the goal line sits
const BONUS_ZONE = 0.3      // past the line, the runner reaches the end at goal × 1.3

/** Runner position on the track, 4..96 %. */
export function runnerPos(sales: number, goal: number): number {
  if (goal <= 0) return 4
  const p = sales <= goal
    ? (sales / goal) * FINISH
    : FINISH + Math.min((sales - goal) / (goal * BONUS_ZONE), 1) * (96 - FINISH)
  return Math.max(4, Math.min(96, p))
}

function day(iso: string, lang: string) {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y, m - 1, d).toLocaleDateString(lang === 'es' ? 'es-MX' : 'en-US',
    { weekday: 'short', day: 'numeric', month: 'short' })
}

export default function TeamBonusPage() {
  const { t, i18n } = useTranslation()
  const lang = i18n.language?.startsWith('en') ? 'en' : 'es'
  const { data, isLoading, isError } = useQuery<TeamBonusWeek | { enabled: false }>({
    queryKey: ['team-bonus'],
    queryFn: () => client.get('/team-bonus/week').then(r => r.data),
    refetchInterval: 60_000,
  })

  return (
    <div className="min-h-screen bg-slate-950 text-white pb-20 md:pb-6">
      <NavBar />
      <main className="max-w-5xl mx-auto p-4 md:p-6 space-y-5">
        {isLoading && <p className="text-slate-400">{t('common.loading', 'Cargando…')}</p>}
        {isError && <p className="text-red-400">{t('teamBonus.loadError')}</p>}
        {data && !data.enabled && (
          <section className="bg-slate-900 border border-slate-800 rounded-xl p-6 text-center space-y-2">
            <h1 className="text-2xl font-bold">{t('teamBonus.title')}</h1>
            <p className="text-slate-400">{t('teamBonus.hidden')}</p>
          </section>
        )}
        {data && data.enabled && !data.configured && (
          <section className="bg-slate-900 border border-slate-800 rounded-xl p-6 text-center space-y-2">
            <h1 className="text-2xl font-bold">{t('teamBonus.title')}</h1>
            <p className="text-slate-400">{t('teamBonus.notConfigured')}</p>
          </section>
        )}
        {data && data.enabled && data.configured && <Race data={data} lang={lang} />}
      </main>
    </div>
  )
}

function Race({ data, lang }: { data: TeamBonusWeek; lang: string }) {
  const { t } = useTranslation()
  const pos = runnerPos(data.sales_cents, data.goal_cents)
  const runner = data.runner === 'car' ? '🏎️' : '🏇'
  const pct = (data.rate_bp / 100).toLocaleString(lang === 'es' ? 'es-MX' : 'en-US', { maximumFractionDigits: 2 })

  return (
    <section className="bg-slate-900 border border-slate-800 rounded-2xl p-5 md:p-7 space-y-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-2xl font-bold">{t('teamBonus.title')}</h1>
        <span className="text-slate-400 text-sm">{day(data.week_start, lang)} – {day(data.week_end, lang)}</span>
      </div>

      {data.practice && data.start_date && (
        <p className="bg-amber-900/40 border border-amber-700 text-amber-200 rounded-lg px-4 py-2 text-center">
          {t('teamBonus.practice', { date: day(data.start_date, lang) })}
        </p>
      )}

      <div className="text-center">
        <div className="text-slate-400">{t('teamBonus.sales')}</div>
        <div className="text-5xl md:text-7xl font-extrabold text-sky-400 leading-tight">{formatMXN(data.sales_cents)}</div>
        <div className="text-lg">
          {data.reached
            ? t('teamBonus.crossed', { pct })
            : t('teamBonus.remaining', { amount: formatMXN(data.remaining_cents) })}
        </div>
      </div>

      <div className="flex justify-center">
        <div className="flex items-center gap-3 border border-amber-500 rounded-full px-5 py-2 bg-slate-950">
          <span className="text-slate-400 text-sm">{t('teamBonus.tips')}</span>
          <span className="text-2xl font-bold text-amber-400">{formatMXN(data.tips_cents)}</span>
        </div>
      </div>

      <div>
        <div className="relative h-36 rounded-xl overflow-hidden border border-slate-700"
             style={{ background: 'repeating-linear-gradient(90deg,#166534 0 60px,#15803d 60px 120px)' }}
             role="img" aria-label={t('teamBonus.trackLabel', { pos: Math.round(pos) })}>
          <div className="absolute inset-x-0 top-1/2 h-0.5 bg-white/30" />
          <div className="absolute inset-y-0 right-0 bg-yellow-400/20" style={{ left: `${FINISH}%` }}>
            <span className="absolute top-2 left-3 text-xs font-semibold text-yellow-300">{t('teamBonus.bonusZone')}</span>
          </div>
          <div className="absolute inset-y-0 w-4"
               style={{ left: `${FINISH}%`, background: 'conic-gradient(#fff 25%,#111 0 50%,#fff 0 75%,#111 0) 0 0/16px 16px' }} />
          <div className="absolute top-1.5 -translate-x-1/2 bg-black text-xs font-bold px-2 py-0.5 rounded whitespace-nowrap"
               style={{ left: `${FINISH}%` }}>
            {t('teamBonus.goal')} {formatMXN(data.goal_cents)}
          </div>
          <div className="absolute bottom-5 text-6xl leading-none transition-[left] duration-700 motion-reduce:transition-none"
               style={{ left: `${pos}%`, transform: 'translateX(-50%) scaleX(-1)' }}>
            {runner}
          </div>
        </div>
      </div>

      <p className={`text-center text-xl font-semibold ${data.reached ? 'text-yellow-300' : ''}`}>
        {data.reached ? t('teamBonus.cheerWin') : t('teamBonus.cheer')}
      </p>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div className="bg-slate-800 border border-slate-700 rounded-xl px-4 py-3">
          <div className="text-slate-400 text-sm">{t('teamBonus.bonusTeam')}</div>
          <div className="text-2xl font-bold">{formatMXN(data.bonus_cents)}</div>
        </div>
        <div className="bg-slate-800 border border-slate-700 rounded-xl px-4 py-3">
          <div className="text-slate-400 text-sm">{t('teamBonus.bonusEach', { n: data.staff_count })}</div>
          <div className="text-2xl font-bold">{formatMXN(data.per_person_cents)}</div>
        </div>
      </div>
    </section>
  )
}
