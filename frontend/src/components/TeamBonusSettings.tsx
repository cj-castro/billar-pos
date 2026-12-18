import { useEffect, useState } from 'react'
import toast from 'react-hot-toast'
import { useTranslation } from 'react-i18next'
import client from '../api/client'

/**
 * Ajustes → Meta de la semana (owner). The team bonus screen reads:
 *   team_bonus.goal_cents   weekly sales goal (typed in pesos, stored in cents)
 *   team_bonus.rate_bp      bonus rate (typed in %, stored in basis points)
 *   team_bonus.staff_count  how many people share the bonus
 *   team_bonus.start_date   first Monday that counts (before it: practice)
 *   team_bonus.runner       'horse' | 'car'
 *   team_bonus.enabled      'on' | 'off' -- show or hide the screen and its
 *                           Meta button for everyone (off by default)
 * Empty goal = the screen says the goal is not set up yet.
 */
const K = {
  goal: 'team_bonus.goal_cents',
  rate: 'team_bonus.rate_bp',
  staff: 'team_bonus.staff_count',
  start: 'team_bonus.start_date',
  runner: 'team_bonus.runner',
  enabled: 'team_bonus.enabled',
}
const TRUTHY = new Set(['1', 'true', 't', 'yes', 'y', 'on'])

export function TeamBonusSettings() {
  const { t } = useTranslation()
  const [goal, setGoal] = useState('')
  const [rate, setRate] = useState('')
  const [staff, setStaff] = useState('')
  const [start, setStart] = useState('')
  const [runner, setRunner] = useState<'horse' | 'car'>('horse')
  const [shown, setShown] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    const get = (k: string) => client.get(`/settings/${k}`).then(r => String(r.data?.value ?? ''))
    Promise.all([get(K.goal), get(K.rate), get(K.staff), get(K.start), get(K.runner), get(K.enabled)])
      .then(([g, r, s, d, run, en]) => {
        setShown(TRUTHY.has(en.trim().toLowerCase()))
        setGoal(g ? String(Number(g) / 100) : '')
        setRate(r ? String(Number(r) / 100) : '')
        setStaff(s)
        setStart(d)
        setRunner(run === 'car' ? 'car' : 'horse')
        setLoaded(true)
      })
      // Load failed: keep Save off so it never overwrites the real values with blanks.
      .catch(() => toast.error(t('teamBonus.settingsLoadError')))
  }, [t])

  const save = async () => {
    const g = parseFloat(goal || '0'), r = parseFloat(rate || '0'), s = parseInt(staff || '0', 10)
    if (![g, r, s].every(Number.isFinite) || g < 0 || r < 0 || r > 100 || s < 0) {
      return toast.error(t('teamBonus.settingsInvalid'))
    }
    setSaving(true)
    try {
      await client.put(`/settings/${K.goal}`, { value: String(Math.round(g * 100)) })
      await client.put(`/settings/${K.rate}`, { value: String(Math.round(r * 100)) })
      await client.put(`/settings/${K.staff}`, { value: String(s) })
      await client.put(`/settings/${K.start}`, { value: start })
      await client.put(`/settings/${K.runner}`, { value: runner })
      await client.put(`/settings/${K.enabled}`, { value: shown ? 'on' : 'off' })
      toast.success(t('teamBonus.settingsSaved'))
    } catch (err: any) {
      toast.error(err.response?.data?.message || t('teamBonus.settingsSaveError'))
    } finally { setSaving(false) }
  }

  const input = 'w-full bg-slate-800 border border-slate-700 rounded-lg px-3 py-2 text-base'
  return (
    <section className="bg-slate-900 border border-slate-800 rounded-xl p-4 space-y-3">
      <h2 className="font-semibold">{t('teamBonus.settingsTitle')}</h2>
      <p className="text-xs text-slate-400">{t('teamBonus.settingsHelp')}</p>
      <label className="flex items-center gap-3 text-sm cursor-pointer">
        <input id="tb-shown" type="checkbox" className="w-5 h-5 accent-sky-500"
               checked={shown} onChange={e => setShown(e.target.checked)} />
        <span>{t('teamBonus.settingsShown')}</span>
      </label>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <label className="text-sm space-y-1">
          <span>{t('teamBonus.settingsGoal')}</span>
          <input id="tb-goal" type="number" inputMode="decimal" min="0" step="any" className={input}
                 value={goal} onChange={e => setGoal(e.target.value)} />
        </label>
        <label className="text-sm space-y-1">
          <span>{t('teamBonus.settingsRate')}</span>
          <input id="tb-rate" type="number" inputMode="decimal" min="0" max="100" step="any" className={input}
                 value={rate} onChange={e => setRate(e.target.value)} />
        </label>
        <label className="text-sm space-y-1">
          <span>{t('teamBonus.settingsStaff')}</span>
          <input id="tb-staff" type="number" inputMode="numeric" min="0" step="1" className={input}
                 value={staff} onChange={e => setStaff(e.target.value)} />
        </label>
        <label className="text-sm space-y-1">
          <span>{t('teamBonus.settingsStart')}</span>
          <input id="tb-start" type="date" className={input}
                 value={start} onChange={e => setStart(e.target.value)} />
        </label>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span>{t('teamBonus.settingsRunner')}</span>
        {(['horse', 'car'] as const).map(r => (
          <button key={r} type="button" onClick={() => setRunner(r)} aria-pressed={runner === r}
                  className={`px-3 py-2 rounded-lg border ${runner === r ? 'bg-sky-600 border-sky-500' : 'border-slate-700'}`}>
            {r === 'horse' ? `🏇 ${t('teamBonus.horse')}` : `🏎️ ${t('teamBonus.car')}`}
          </button>
        ))}
      </div>
      <button type="button" onClick={save} disabled={!loaded || saving}
              className="bg-sky-600 hover:bg-sky-500 disabled:opacity-50 px-4 py-2 rounded-lg font-semibold">
        {saving ? t('teamBonus.saving') : t('teamBonus.save')}
      </button>
    </section>
  )
}
