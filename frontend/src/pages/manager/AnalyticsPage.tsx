/**
 * Analytics panels — ADMIN ONLY (shown inside Reportes, see ReportsHub).
 *
 * Every tab reads /api/v1/analytics/*, which in turn reads only v_bola8_* views.
 * Money arrives as INTEGER CENTS and is rendered with formatMXN(); charts divide
 * by 100 at render time so no float ever carries a peso amount around.
 *
 * The cost-coverage banner is deliberately not dismissible. Reported margin is
 * ~97% because 64 of 76 inventory items have no unit cost, and a margin shown
 * without its coverage is a number the owner will act on and shouldn't.
 */
import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Legend, Line, ComposedChart,
  ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis,
} from 'recharts'
import client from '../../api/client'
import { formatMXN, formatUnitCost } from '../../utils/money'
import { CostEntry } from '../../components/CostEntry'
import { QueryState } from '../../components/QueryState'

export type AnalyticsTab = 'resumen' | 'rentabilidad' | 'billar' | 'menu' | 'caja'
  | 'inventario' | 'costos' | 'personal' | 'riesgos'

const DIAS_ISO = ['', 'Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom']

// Brand-neutral categorical palette, distinguishable in dark UI.
const C = {
  sales: '#38bdf8', profit: '#34d399', cost: '#fb7185',
  warn: '#fbbf24', muted: '#94a3b8', accent: '#a78bfa',
}
const QUADRANT_COLOR: Record<string, string> = {
  ESTRELLA: '#34d399', CABALLO: '#38bdf8', ROMPECABEZAS: '#fbbf24', PERRO: '#fb7185',
  SIN_COSTO: '#64748b',
}
const QUADRANT_LABEL: Record<string, string> = {
  ESTRELLA: 'Estrella — popular y rentable',
  CABALLO: 'Caballo — popular, margen bajo',
  ROMPECABEZAS: 'Rompecabezas — rentable, poco vendido',
  PERRO: 'Perro — ni popular ni rentable',
  SIN_COSTO: 'Sin costo — falta capturar el costo; no se clasifica',
}

const pesos = (cents: number) => (cents ?? 0) / 100
/** For profit series: keep null as null so charts leave a gap instead of a fake $0. */
const pesosN = (cents: number | null | undefined) => (cents == null ? null : cents / 100)
/** Share of item sales that must be fully costed before a profit is shown (= backend). */
const MARGIN_OK_PCT = 80

function Card({ title, value, sub, tone = 'default' }: {
  title: string; value: string; sub?: string
  tone?: 'default' | 'good' | 'bad' | 'warn'
}) {
  const toneClass = tone === 'good' ? 'text-emerald-400'
    : tone === 'bad' ? 'text-red-400'
    : tone === 'warn' ? 'text-yellow-400' : 'text-slate-100'
  return (
    <div className="bg-slate-800 rounded-xl p-4 border border-slate-700">
      <div className="text-xs text-slate-400 uppercase tracking-wide">{title}</div>
      <div className={`text-2xl font-bold mt-1 font-mono ${toneClass}`}>{value}</div>
      {sub && <div className="text-xs text-slate-500 mt-1">{sub}</div>}
    </div>
  )
}

function Delta({ v }: { v: number | null }) {
  if (v == null) return <span className="text-slate-500">—</span>
  const good = v >= 0
  return (
    <span className={good ? 'text-emerald-400' : 'text-red-400'}>
      {good ? '▲' : '▼'} {Math.abs(v).toFixed(1)}%
    </span>
  )
}

/** Permanent, non-dismissible honesty banner on every margin surface.
 *  Below MARGIN_OK_PCT the backend returns no profit at all; this says why. */
function CoverageBanner({ pct, reexp, onFix }: {
  pct: number | null | undefined; reexp?: number | null; onFix?: () => void
}) {
  if (pct == null) return null
  const ok = pct >= MARGIN_OK_PCT
  return (
    <div className={`rounded-xl p-3 mb-4 border text-sm ${
      ok ? 'bg-slate-800 border-slate-700 text-slate-300'
         : 'bg-amber-950/40 border-amber-700 text-amber-200'}`}>
      <b>Cobertura de costo: {pct.toFixed(1)}%</b>
      {ok ? (
        <> — la utilidad mostrada se basa en ventas con costo completo.</>
      ) : (
        <> — solo {pct.toFixed(1)}% de la venta de artículos tiene costo completo (se
        necesita {MARGIN_OK_PCT}%). La utilidad <b>no se muestra</b> para no dar un número
        falso.{' '}
        {onFix
          ? <button onClick={onFix} className="underline font-bold">Capturar costos faltantes →</button>
          : <>Captura los costos faltantes en la pestaña <b>Costos</b>.</>}</>
      )}
      {reexp != null && reexp > 0 && (
        <div className="text-xs mt-1 opacity-80">
          {reexp.toFixed(0)}% de la venta con costo usa el costo actual aplicado a ventas
          pasadas (estimado).
        </div>
      )}
    </div>
  )
}

/** Profit card value: the amount, or "—" plus why it is withheld. */
function profitSub(cents: number | null | undefined, cobertura: number | null | undefined) {
  return cents == null
    ? `Sin costo suficiente (${(cobertura ?? 0).toFixed(0)}% de ventas con costo)`
    : undefined
}

function ChartFrame({ title, note, children, height = 280 }: {
  title: string; note?: string; children: React.ReactElement; height?: number
}) {
  return (
    <div className="bg-slate-800 rounded-xl p-4 border border-slate-700">
      <div className="font-bold mb-1">{title}</div>
      {note && <div className="text-xs text-slate-500 mb-2">{note}</div>}
      <ResponsiveContainer width="100%" height={height}>{children}</ResponsiveContainer>
    </div>
  )
}

const tooltipStyle = {
  contentStyle: { background: '#1e293b', border: '1px solid #475569', borderRadius: 8 },
  labelStyle: { color: '#e2e8f0' },
}

/** Recharts hands the formatter a loosely-typed ValueType; charts carry pesos,
 *  so convert back to cents before formatting to keep one money renderer. */
const moneyFmt = (v: any) => formatMXN(Math.round(Number(v) * 100))

function Empty({ children }: { children: React.ReactNode }) {
  return <div className="text-slate-500 text-sm p-6 text-center">{children}</div>
}

/**
 * One Analítica panel, rendered inside Reportes (ReportsHub, batch D3). The hub
 * owns the nav bar, the shared date range and the page/sub-tab navigation;
 * `onNavigate` lets a panel jump to another (e.g. "corregir costos" → Costos).
 */
export default function AnalyticsPanel({ tab, from, to, onNavigate }: {
  tab: AnalyticsTab; from: string; to: string; onNavigate: (tab: AnalyticsTab) => void
}) {
  const params = { from, to }

  const q = <T,>(key: string, url: string, enabled: boolean, withDates = true) =>
    useQuery<T>({
      queryKey: [key, withDates ? from : '', withDates ? to : ''],
      queryFn: () => client.get(url, withDates ? { params } : undefined).then(r => r.data),
      enabled,
    })

  const health     = q<any>('an-health', '/analytics/health', true, false)
  const overview   = q<any>('an-overview', '/analytics/overview', tab === 'resumen')
  const rent       = q<any>('an-rent', '/analytics/profitability', tab === 'rentabilidad')
  const billar     = q<any>('an-billar', '/analytics/pool-tables', tab === 'billar')
  const menu       = q<any>('an-menu', '/analytics/menu-engineering', tab === 'menu')
  const caja       = q<any>('an-caja', '/analytics/cash-flow', tab === 'caja')
  const inv        = q<any>('an-inv', '/analytics/inventory', tab === 'inventario', false)
  const costos     = q<any>('an-costos', '/analytics/cost-coverage', tab === 'costos')
  const personal   = q<any>('an-personal', '/analytics/staff', tab === 'personal')
  const riesgos    = q<any>('an-riesgos', '/analytics/anomalies', tab === 'riesgos')

  const notReady = health.data && !health.data.ready
  const fix = () => onNavigate('costos')

  return (
    <>
      {notReady && (
        <div className="bg-red-950/50 border border-red-700 text-red-200 rounded-xl p-4 mb-4">
          <b>Capa analítica incompleta</b> — faltan {health.data.missing_views.length} vistas.
          <div className="text-sm mt-2">
            Se reconstruyen al reiniciar el backend (<code className="bg-slate-800 px-1 rounded">docker compose restart backend</code>).
            Si el aviso sigue, revisa el registro del backend.
          </div>
          <details className="text-xs mt-2 text-red-300/80">
            <summary className="cursor-pointer">Ver vistas faltantes</summary>
            <div className="mt-1">{health.data.missing_views.join(', ')}</div>
          </details>
        </div>
      )}

      {/* QueryState: a failed request says so (it used to read as "Sin datos"),
          and "actualizando…" shows while a new range replaces the old numbers. */}
      {tab === 'resumen'      && <QueryState query={overview}><Resumen d={overview.data} loading={false} onFix={fix} /></QueryState>}
      {tab === 'rentabilidad' && <QueryState query={rent}><Rentabilidad d={rent.data} loading={false} onFix={fix} /></QueryState>}
      {tab === 'billar'       && <QueryState query={billar}><Billar d={billar.data} loading={false} /></QueryState>}
      {tab === 'menu'         && <QueryState query={menu}><Menu d={menu.data} loading={false} onFix={fix} /></QueryState>}
      {tab === 'caja'         && <QueryState query={caja}><Caja d={caja.data} loading={false} /></QueryState>}
      {tab === 'inventario'   && <QueryState query={inv}><Inventario d={inv.data} loading={false} /></QueryState>}
      {tab === 'costos'       && <QueryState query={costos}><Costos d={costos.data} loading={false} /></QueryState>}
      {tab === 'personal'     && <QueryState query={personal}><Personal d={personal.data} loading={false} /></QueryState>}
      {tab === 'riesgos'      && <QueryState query={riesgos}><Riesgos d={riesgos.data} loading={false} /></QueryState>}
    </>
  )
}

/* ── Resumen (Executive) ─────────────────────────────────────────────────── */
function Resumen({ d, loading, onFix }: { d: any; loading: boolean; onFix?: () => void }) {
  if (loading) return <Empty>Cargando…</Empty>
  if (!d) return <Empty>Sin datos.</Empty>
  const t = d.totales, v = d.variacion_pct

  const serie = d.serie_diaria.map((r: any) => ({
    fecha: r.fecha.slice(5),
    ventas: pesos(r.ventas_cents),
    utilidad: pesosN(r.utilidad_cents),
    billar: pesos(r.billar_cents),
  }))

  return (
    <div className="space-y-4">
      <CoverageBanner pct={t.cobertura_costo_pct} reexp={t.reexpresado_pct} onFix={onFix} />

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Card title="Ventas" value={formatMXN(t.ventas_cents)}
              sub={`${t.tickets} tickets · ${t.dias_operados} días`} />
        <Card title="Utilidad bruta" value={formatMXN(t.utilidad_total_cents)}
              sub={profitSub(t.utilidad_total_cents, t.cobertura_costo_pct)
                   ?? `Artículos ${formatMXN(t.utilidad_cents)} (margen ${t.margen_pct?.toFixed(1)}%) + billar ${formatMXN(t.billar_cents)}`}
              tone={t.utilidad_total_cents == null ? 'warn' : 'good'} />
        <Card title="Ticket promedio" value={formatMXN(t.ticket_promedio_cents)}
              sub={`Venta diaria ${formatMXN(t.venta_diaria_promedio_cents)}`} />
        <Card title="Propinas" value={formatMXN(t.propinas_cents)}
              sub={`Descuentos ${formatMXN(t.descuentos_cents)}`} />
      </div>

      <div className="bg-slate-800 rounded-xl p-4 border border-slate-700 text-sm
                      flex flex-wrap gap-6">
        <span>vs. periodo anterior ({d.comparativo.from} → {d.comparativo.to}):</span>
        <span>Ventas <Delta v={v.ventas} /></span>
        <span>Tickets <Delta v={v.tickets} /></span>
        <span>Utilidad {v.utilidad == null
          ? <span className="text-slate-500" title="Ambos periodos necesitan costos completos para compararse">—</span>
          : <Delta v={v.utilidad} />}</span>
      </div>

      <ChartFrame title="Ventas y utilidad por día"
        note="El billar se muestra aparte: no tiene costo de insumo, así que es margen casi puro.">
        <ComposedChart data={serie}>
          <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
          <XAxis dataKey="fecha" stroke={C.muted} fontSize={11} />
          <YAxis stroke={C.muted} fontSize={11} />
          <Tooltip {...tooltipStyle} formatter={moneyFmt} />
          <Legend />
          <Bar dataKey="ventas" name="Ventas" fill={C.sales} />
          <Bar dataKey="billar" name="Billar" fill={C.accent} />
          <Line type="monotone" dataKey="utilidad" name="Utilidad" stroke={C.profit}
                strokeWidth={2} dot={false} />
        </ComposedChart>
      </ChartFrame>

      <div className="grid lg:grid-cols-2 gap-4">
        <ChartFrame title="Mezcla de pago (corregida)"
          note="Los pagos divididos se reparten por monto real. La vista kpis_diarios los cuenta dos veces.">
          <BarChart data={d.mezcla_pago.map((m: any) => ({
            metodo: m.metodo, monto: pesos(m.monto_cents), propina: pesos(m.propina_cents),
          }))}>
            <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
            <XAxis dataKey="metodo" stroke={C.muted} fontSize={11} />
            <YAxis stroke={C.muted} fontSize={11} />
            <Tooltip {...tooltipStyle} formatter={moneyFmt} />
            <Legend />
            <Bar dataKey="monto" name="Ventas" fill={C.sales} />
            <Bar dataKey="propina" name="Propinas" fill={C.warn} />
          </BarChart>
        </ChartFrame>

        <ChartFrame title="Venta y utilidad por hora">
          <ComposedChart data={d.por_hora.map((h: any) => ({
            hora: `${h.hora}h`, venta: pesos(h.venta_cents), utilidad: pesosN(h.utilidad_cents),
          }))}>
            <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
            <XAxis dataKey="hora" stroke={C.muted} fontSize={11} />
            <YAxis stroke={C.muted} fontSize={11} />
            <Tooltip {...tooltipStyle} formatter={moneyFmt} />
            <Legend />
            <Area type="monotone" dataKey="venta" name="Venta" fill={C.sales}
                  stroke={C.sales} fillOpacity={0.25} />
            <Line type="monotone" dataKey="utilidad" name="Utilidad" stroke={C.profit}
                  strokeWidth={2} dot={false} />
          </ComposedChart>
        </ChartFrame>
      </div>

      <div className="grid lg:grid-cols-2 gap-4">
        <ChartFrame title="Por categoría">
          <BarChart layout="vertical"
                    data={d.por_categoria.slice(0, 10).map((c: any) => ({
                      categoria: c.categoria, venta: pesos(c.venta_cents),
                      utilidad: pesosN(c.utilidad_cents),
                    }))} margin={{ left: 40 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
            <XAxis type="number" stroke={C.muted} fontSize={11} />
            <YAxis type="category" dataKey="categoria" stroke={C.muted} fontSize={10}
                   width={110} />
            <Tooltip {...tooltipStyle} formatter={moneyFmt} />
            <Legend />
            <Bar dataKey="venta" name="Venta" fill={C.sales} />
            <Bar dataKey="utilidad" name="Utilidad" fill={C.profit} />
          </BarChart>
        </ChartFrame>

        <ChartFrame title="Pronóstico 7 días"
          note="Promedio del mismo día de la semana en las últimas 8 semanas (vista forecast_semanal).">
          <BarChart data={d.pronostico_7d.map((f: any) => ({
            dia: `${f.dia.slice(0, 3)} ${f.fecha.slice(8)}`,
            ventas: pesos(f.ventas_cents),
          }))}>
            <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
            <XAxis dataKey="dia" stroke={C.muted} fontSize={11} />
            <YAxis stroke={C.muted} fontSize={11} />
            <Tooltip {...tooltipStyle} formatter={moneyFmt} />
            <Bar dataKey="ventas" name="Pronóstico" fill={C.accent} />
          </BarChart>
        </ChartFrame>
      </div>
    </div>
  )
}

/* ── Fixed costs editor (batch C) ────────────────────────────────────────── */
/** Rent, payroll, utilities... Every profit and break-even figure depends on
 *  these, and a new pool hall must enter its own. ADMIN-only, audited. */
function FixedCostsEditor() {
  const qc = useQueryClient()
  const list = useQuery<any>({
    queryKey: ['an-fixed'],
    queryFn: () => client.get('/analytics/fixed-costs').then(r => r.data),
  })
  const [edit, setEdit] = useState<Record<string, string>>({})
  const [nuevo, setNuevo] = useState({ concepto: '', categoria: '', mensual: '' })
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['an-fixed'] })
    qc.invalidateQueries({ queryKey: ['an-rent'] })
  }
  const run = async (fn: () => Promise<any>) => {
    setBusy(true); setErr(null)
    try { await fn(); refresh() } catch (e: any) {
      setErr(e.response?.data?.error || e.response?.data?.message || 'No se pudo guardar')
    } finally { setBusy(false) }
  }
  const save = (c: any) => run(async () => {
    const pesosVal = parseFloat(edit[c.id])
    if (!(pesosVal >= 0)) throw { response: { data: { error: 'Monto inválido' } } }
    await client.put(`/analytics/fixed-costs/${c.id}`, { mensual_cents: Math.round(pesosVal * 100) })
    setEdit(prev => { const n = { ...prev }; delete n[c.id]; return n })
  })
  const remove = (c: any) => {
    if (!window.confirm(`¿Quitar "${c.concepto}" de los costos fijos?`)) return
    run(() => client.put(`/analytics/fixed-costs/${c.id}`, { mensual_cents: c.mensual_cents, is_active: false }))
  }
  const add = () => run(async () => {
    const pesosVal = parseFloat(nuevo.mensual)
    if (!nuevo.concepto.trim() || !(pesosVal >= 0)) throw { response: { data: { error: 'Escribe el concepto y el monto mensual' } } }
    await client.post('/analytics/fixed-costs', {
      concepto: nuevo.concepto.trim(), categoria: nuevo.categoria.trim() || undefined,
      mensual_cents: Math.round(pesosVal * 100),
    })
    setNuevo({ concepto: '', categoria: '', mensual: '' })
  })

  const d = list.data
  return (
    <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
      <div className="p-3 font-bold border-b border-slate-700 flex justify-between">
        <span>Costos fijos mensuales</span>
        {d && <span className="font-mono">{formatMXN(d.total_mensual_cents)}/mes</span>}
      </div>
      <div className="p-3">
        <QueryState query={list}>
          {err && <div className="text-sm text-red-300 mb-2">⚠ {err}</div>}
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-slate-400">
              <th className="p-2">Concepto</th><th className="p-2">Categoría</th>
              <th className="p-2 text-right">Mensual</th><th className="p-2 text-right">% del total</th><th />
            </tr></thead>
            <tbody>
              {d?.conceptos.map((c: any) => (
                <tr key={c.id} className="border-t border-slate-700/60">
                  <td className="p-2">{c.concepto}</td>
                  <td className="p-2 text-xs text-slate-400">{c.categoria}</td>
                  <td className="p-2 text-right">
                    {edit[c.id] == null ? (
                      <button onClick={() => setEdit({ ...edit, [c.id]: String(c.mensual_cents / 100) })}
                        className="font-mono hover:text-sky-300" title="Editar monto">{formatMXN(c.mensual_cents)} ✏️</button>
                    ) : (
                      <form className="flex justify-end gap-1" onSubmit={e => { e.preventDefault(); save(c) }}>
                        <span className="text-slate-500">$</span>
                        <input type="number" min={0} step={0.01} autoFocus value={edit[c.id]}
                          onChange={e => setEdit({ ...edit, [c.id]: e.target.value })}
                          className="w-28 bg-slate-700 border border-slate-600 rounded px-2 py-0.5 font-mono text-right" />
                        <button disabled={busy} className="text-xs bg-emerald-700 px-2 rounded">OK</button>
                        <button type="button" onClick={() => setEdit(prev => { const n = { ...prev }; delete n[c.id]; return n })}
                          className="text-xs text-slate-400">✕</button>
                      </form>
                    )}
                  </td>
                  <td className="p-2 text-right font-mono text-slate-400">
                    {d.total_mensual_cents ? (c.mensual_cents / d.total_mensual_cents * 100).toFixed(1) : '0'}%</td>
                  <td className="p-2 text-right">
                    <button onClick={() => remove(c)} disabled={busy} title="Quitar"
                      className="text-xs text-red-400 hover:text-red-300">Quitar</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <form className="flex flex-wrap gap-2 mt-3 items-center" onSubmit={e => { e.preventDefault(); add() }}>
            <input value={nuevo.concepto} onChange={e => setNuevo({ ...nuevo, concepto: e.target.value })}
              placeholder="Nuevo concepto (p. ej. Renta)"
              className="flex-1 min-w-[10rem] bg-slate-700 border border-slate-600 rounded px-2 py-1 text-sm" />
            <input value={nuevo.categoria} onChange={e => setNuevo({ ...nuevo, categoria: e.target.value })}
              placeholder="Categoría" className="w-32 bg-slate-700 border border-slate-600 rounded px-2 py-1 text-sm" />
            <span className="text-slate-500">$</span>
            <input type="number" min={0} step={0.01} value={nuevo.mensual}
              onChange={e => setNuevo({ ...nuevo, mensual: e.target.value })} placeholder="por mes"
              className="w-28 bg-slate-700 border border-slate-600 rounded px-2 py-1 text-sm font-mono" />
            <button disabled={busy} className="bg-sky-700 hover:bg-sky-600 px-3 py-1 rounded text-sm font-semibold disabled:opacity-50">
              Agregar</button>
          </form>
          <p className="text-xs text-slate-500 mt-2">
            Los cambios aplican a todo el historial (aún no hay fechas de vigencia por concepto).
          </p>
        </QueryState>
      </div>
    </div>
  )
}

/* ── Rentabilidad (net profit vs fixed costs) ────────────────────────────── */
function Rentabilidad({ d, loading, onFix }: { d: any; loading: boolean; onFix?: () => void }) {
  if (loading) return <Empty>Cargando…</Empty>
  if (!d) return <Empty>Sin datos.</Empty>
  const r = d.resultado, cf = d.costos_fijos, eq = d.equilibrio, rg = d.rango

  const serie = d.serie_diaria.map((s: any) => ({
    fecha: s.fecha.slice(5),
    bruta: pesosN(s.utilidad_bruta_cents),
    fijo: pesos(s.costo_fijo_cents),
    neta: pesosN(s.utilidad_neta_cents),
  }))

  const esc = d.escenarios.map((e: any) => ({
    cogs: `${e.cogs_pct}%`,
    neta: pesos(e.utilidad_neta_mensual_cents),
    positivo: e.utilidad_neta_cents >= 0,
  }))

  const unreliable = !r.margen_confiable

  return (
    <div className="space-y-4">
      {unreliable && (
        <div className="bg-amber-950/40 border border-amber-700 text-amber-100 rounded-xl p-4">
          <div className="font-bold mb-1">Aún no se puede calcular tu utilidad real</div>
          <div className="text-sm">
            Solo el <b>{(r.cobertura_costo_pct ?? 0).toFixed(1)}%</b> de la venta de artículos
            tiene costo completo (se necesita {MARGIN_OK_PCT}%). Con{' '}
            <b>{formatMXN(cf.mensual_cents)}/mes</b> de costos fijos, el costo real decide entre
            ganar o perder dinero. Mientras tanto usa los <b>escenarios</b> y el{' '}
            <b>COGS de equilibrio</b> de abajo: no dependen de los costos capturados.{' '}
            {onFix && <button onClick={onFix} className="underline font-bold">Capturar costos faltantes →</button>}
          </div>
        </div>
      )}

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Card title="Ventas" value={formatMXN(r.ventas_cents)}
              sub={`${rg.dias_calendario} días · ${rg.dias_operados} operados`} />
        <Card title="Utilidad bruta" value={formatMXN(r.utilidad_bruta_cents)}
              sub={profitSub(r.utilidad_bruta_cents, r.cobertura_costo_pct)
                   ?? `Artículos ${formatMXN(r.utilidad_articulos_cents)} + billar ${formatMXN(r.billar_cents)}`}
              tone={r.utilidad_bruta_cents == null ? 'warn' : 'good'} />
        <Card title="Costos fijos del periodo" value={formatMXN(r.costos_fijos_cents)}
              sub={`${formatMXN(cf.mensual_cents)}/mes · ${formatMXN(cf.diario_cents)}/día`
                   + ((r.cortesias_cents || r.consumo_personal_cents)
                      ? ` · además: cortesías ${formatMXN(r.cortesias_cents ?? 0)}, personal ${formatMXN(r.consumo_personal_cents ?? 0)} (a costo)` : '')}
              tone="warn" />
        <Card title="Utilidad neta" value={formatMXN(r.utilidad_neta_cents)}
              sub={profitSub(r.utilidad_neta_cents, r.cobertura_costo_pct)
                   ?? `${formatMXN(r.utilidad_neta_mensual_cents)}/mes`}
              tone={r.utilidad_neta_cents == null ? 'warn' : r.utilidad_neta_cents >= 0 ? 'good' : 'bad'} />
      </div>

      <div className="grid lg:grid-cols-2 gap-4">
        <div className="bg-slate-800 rounded-xl p-4 border border-slate-700">
          <div className="font-bold mb-2">Punto de equilibrio</div>
          <div className="space-y-2 text-sm">
            <div className="flex justify-between border-b border-slate-700 pb-2">
              <span className="text-slate-400">Venta diaria necesaria</span>
              <span className="font-mono">{formatMXN(eq.venta_diaria_necesaria_cents)}</span>
            </div>
            <div className="flex justify-between border-b border-slate-700 pb-2">
              <span className="text-slate-400">Venta diaria actual</span>
              <span className={`font-mono ${
                eq.venta_diaria_actual_cents >= eq.venta_diaria_necesaria_cents
                  ? 'text-emerald-400' : 'text-red-400'}`}>
                {formatMXN(eq.venta_diaria_actual_cents)}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-400">COGS máximo tolerable</span>
              <span className="font-mono text-amber-400 font-bold">
                {eq.cogs_equilibrio_pct}%</span>
            </div>
            <div className="text-xs text-slate-500 pt-1">{eq.nota}</div>
          </div>
        </div>

        <ChartFrame title="Utilidad neta mensual según el COGS real" height={220}
          note="El COGS real es desconocido hoy. Cada barra es un escenario.">
          <BarChart data={esc}>
            <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
            <XAxis dataKey="cogs" stroke={C.muted} fontSize={11} />
            <YAxis stroke={C.muted} fontSize={11} />
            <Tooltip {...tooltipStyle} formatter={moneyFmt} />
            <Bar dataKey="neta" name="Utilidad neta / mes">
              {esc.map((e: any, i: number) => (
                <Cell key={i} fill={e.positivo ? C.profit : C.cost} />
              ))}
            </Bar>
          </BarChart>
        </ChartFrame>
      </div>

      <ChartFrame title="Utilidad bruta vs. costo fijo diario"
        note="La línea es el costo fijo de cada día. Todo lo que quede por debajo es un día en pérdida.">
        <ComposedChart data={serie}>
          <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
          <XAxis dataKey="fecha" stroke={C.muted} fontSize={11} />
          <YAxis stroke={C.muted} fontSize={11} />
          <Tooltip {...tooltipStyle} formatter={moneyFmt} />
          <Legend />
          <Bar dataKey="bruta" name="Utilidad bruta" fill={C.profit} />
          <Line type="monotone" dataKey="fijo" name="Costo fijo diario" stroke={C.cost}
                strokeWidth={2} dot={false} strokeDasharray="5 4" />
        </ComposedChart>
      </ChartFrame>

      <FixedCostsEditor />
    </div>
  )
}

/* ── Billar (pool table earnings) ────────────────────────────────────────── */
function Billar({ d, loading }: { d: any; loading: boolean }) {
  if (loading) return <Empty>Cargando…</Empty>
  if (!d) return <Empty>Sin datos.</Empty>
  const r = d.resumen

  return (
    <div className="space-y-4">
      <div className="bg-violet-950/40 border border-violet-700 text-violet-100 rounded-xl p-4">
        <div className="font-bold mb-1">🎱 El billar es la venta más limpia del negocio</div>
        <div className="text-sm">
          {d.nota} En este periodo generó <b>{formatMXN(r.ingreso_total_cents)}</b>, que cubre por
          sí solo el <b>{r.cubre_costos_fijos_pct}%</b> de los{' '}
          {formatMXN(r.costos_fijos_periodo_cents)} de costos fijos.
        </div>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Card title="Ingreso por billar" value={formatMXN(r.ingreso_total_cents)}
              sub={`${r.pct_de_ventas_totales}% de las ventas totales`} tone="good" />
        <Card title="Horas jugadas" value={`${r.horas_totales.toLocaleString('es-MX')} h`}
              sub={`${r.sesiones} sesiones · ${r.mesas_activas} mesas`} />
        <Card title="Ingreso por hora" value={formatMXN(r.ingreso_por_hora_cents)} />
        <Card title="Ingreso por día" value={formatMXN(r.ingreso_diario_cents)}
              sub="promedio sobre días calendario" />
      </div>

      <div className="grid lg:grid-cols-2 gap-4">
        <ChartFrame title="Ingreso por mesa">
          <BarChart data={d.mesas.map((m: any) => ({
            mesa: m.mesa, ingreso: pesos(m.ingreso_cents), horas: m.horas,
          }))}>
            <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
            <XAxis dataKey="mesa" stroke={C.muted} fontSize={11} />
            <YAxis stroke={C.muted} fontSize={11} />
            <Tooltip {...tooltipStyle} formatter={moneyFmt} />
            <Bar dataKey="ingreso" name="Ingreso" fill={C.accent} />
          </BarChart>
        </ChartFrame>

        <ChartFrame title="Ingreso por día de la semana">
          <BarChart data={d.por_dia_semana.map((x: any) => ({
            dia: DIAS_ISO[x.dia_semana_iso] ?? x.dia_semana_iso,
            ingreso: pesos(x.ingreso_cents),
          }))}>
            <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
            <XAxis dataKey="dia" stroke={C.muted} fontSize={11} />
            <YAxis stroke={C.muted} fontSize={11} />
            <Tooltip {...tooltipStyle} formatter={moneyFmt} />
            <Bar dataKey="ingreso" name="Ingreso" fill={C.accent} />
          </BarChart>
        </ChartFrame>
      </div>

      <ChartFrame title="Ingreso diario de billar">
        <AreaChart data={d.serie_diaria.map((s: any) => ({
          fecha: s.fecha.slice(5), ingreso: pesos(s.ingreso_cents),
        }))}>
          <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
          <XAxis dataKey="fecha" stroke={C.muted} fontSize={11} />
          <YAxis stroke={C.muted} fontSize={11} />
          <Tooltip {...tooltipStyle} formatter={moneyFmt} />
          <Area type="monotone" dataKey="ingreso" name="Ingreso" stroke={C.accent}
                fill={C.accent} fillOpacity={0.25} />
        </AreaChart>
      </ChartFrame>

      <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
        <div className="p-3 font-bold border-b border-slate-700">
          Detalle por mesa
          <div className="text-xs text-slate-500 font-normal mt-1">
            La tarifa por hora es prácticamente igual en todas las mesas, así que las
            diferencias de ingreso son diferencias de <b>uso</b>, no de precio.
          </div>
        </div>
        <table className="w-full text-sm">
          <thead className="bg-slate-900">
            <tr className="text-left text-xs text-slate-400">
              <th className="p-2">Mesa</th><th className="p-2">Nombre</th>
              <th className="p-2 text-right">Ingreso</th><th className="p-2 text-right">% billar</th>
              <th className="p-2 text-right">Horas</th><th className="p-2 text-right">Sesiones</th>
              <th className="p-2 text-right">$/hora</th>
              <th className="p-2 text-right">Min. gratis</th>
              <th className="p-2 text-right">Días activa</th>
              <th className="p-2 text-right">Editadas</th>
            </tr>
          </thead>
          <tbody>
            {d.mesas.map((m: any) => (
              <tr key={m.mesa} className="border-t border-slate-700/60 hover:bg-slate-700/40">
                <td className="p-2 font-medium">{m.mesa}</td>
                <td className="p-2 text-xs text-slate-400">{m.nombre}</td>
                <td className="p-2 text-right font-mono text-emerald-400">
                  {formatMXN(m.ingreso_cents)}</td>
                <td className="p-2 text-right font-mono">{m.pct_del_billar}%</td>
                <td className="p-2 text-right font-mono">{m.horas}</td>
                <td className="p-2 text-right font-mono">{m.sesiones}</td>
                <td className="p-2 text-right font-mono">
                  {formatMXN(m.ingreso_por_hora_cents)}</td>
                <td className="p-2 text-right font-mono text-slate-400">
                  {m.minutos_gratis_promo}</td>
                <td className="p-2 text-right font-mono text-slate-400">{m.dias_activa}</td>
                <td className={`p-2 text-right font-mono ${
                  m.sesiones_editadas > 0 ? 'text-amber-400' : 'text-slate-500'}`}>
                  {m.sesiones_editadas}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr className="border-t-2 border-slate-600 bg-slate-900 font-bold">
              <td className="p-2" colSpan={2}>TOTAL</td>
              <td className="p-2 text-right font-mono text-emerald-400">
                {formatMXN(r.ingreso_total_cents)}</td>
              <td className="p-2 text-right font-mono">100%</td>
              <td className="p-2 text-right font-mono">{r.horas_totales}</td>
              <td className="p-2 text-right font-mono">{r.sesiones}</td>
              <td className="p-2 text-right font-mono">
                {formatMXN(r.ingreso_por_hora_cents)}</td>
              <td colSpan={3}></td>
            </tr>
          </tfoot>
        </table>
      </div>
    </div>
  )
}

/* ── Menú (Menu Engineering) ─────────────────────────────────────────────── */
function Menu({ d, loading, onFix }: { d: any; loading: boolean; onFix?: () => void }) {
  const [filtro, setFiltro] = useState<string>('TODOS')
  if (loading) return <Empty>Cargando…</Empty>
  if (!d) return <Empty>Sin datos.</Empty>

  const prods = d.productos.filter((p: any) => filtro === 'TODOS' || p.cuadrante === filtro)
  // Only products with a measured margin are plotted (the rest are SIN_COSTO).
  const scatter = d.productos
    .filter((p: any) => p.cuadrante !== 'SIN_COSTO' && p.margen_pct != null)
    .map((p: any) => ({
      x: p.unidades, y: p.margen_pct, z: pesos(p.utilidad_cents ?? 0),
      producto: p.producto, cuadrante: p.cuadrante,
    }))

  // Coverage weighted by sales (a plain average let a $20 product count like a $20,000 one).
  const ventaTotal = d.productos.reduce((a: number, p: any) => a + p.venta_cents, 0)
  const cobertura = ventaTotal
    ? d.productos.reduce((a: number, p: any) => a + p.venta_cents * (p.cobertura_costo_pct ?? 0), 0) / ventaTotal
    : null

  return (
    <div className="space-y-4">
      <CoverageBanner pct={cobertura} onFix={onFix} />

      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        {(['ESTRELLA', 'CABALLO', 'ROMPECABEZAS', 'PERRO', 'SIN_COSTO'] as const).map(qd => (
          <button key={qd} onClick={() => setFiltro(filtro === qd ? 'TODOS' : qd)}
            className={`text-left rounded-xl p-4 border transition-colors ${
              filtro === qd ? 'border-sky-500 bg-slate-700' : 'border-slate-700 bg-slate-800'
            } hover:bg-slate-700`}>
            <div className="text-xs uppercase tracking-wide"
                 style={{ color: QUADRANT_COLOR[qd] }}>{qd}</div>
            <div className="text-2xl font-bold font-mono">{d.resumen_cuadrantes[qd] ?? 0}</div>
            <div className="text-xs text-slate-500 mt-1">{QUADRANT_LABEL[qd]}</div>
          </button>
        ))}
      </div>

      <ChartFrame title="Matriz de ingeniería de menú" height={340}
        note={scatter.length
          ? `Solo productos con al menos ${MARGIN_OK_PCT}% de su venta con costo completo (${scatter.length}). Comparado contra la MEDIANA de esos productos (${d.medianas.unidades} unidades, ${d.medianas.margen_pct.toFixed(1)}% margen).`
          : `Ningún producto tiene aún ${MARGIN_OK_PCT}% de su venta con costo completo. Captura costos para ver la matriz.`}>
        <ScatterChart margin={{ left: 10, bottom: 10 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
          <XAxis type="number" dataKey="x" name="Unidades" stroke={C.muted} fontSize={11}
                 label={{ value: 'Unidades vendidas', position: 'insideBottom', offset: -5,
                          fill: C.muted, fontSize: 11 }} />
          <YAxis type="number" dataKey="y" name="Margen %" stroke={C.muted} fontSize={11}
                 label={{ value: 'Margen %', angle: -90, position: 'insideLeft',
                          fill: C.muted, fontSize: 11 }} />
          <ZAxis type="number" dataKey="z" range={[40, 400]} />
          <Tooltip {...tooltipStyle} cursor={{ strokeDasharray: '3 3' }}
            content={({ payload }: any) => {
              if (!payload?.length) return null
              const p = payload[0].payload
              return (
                <div className="bg-slate-800 border border-slate-600 rounded-lg p-2 text-xs">
                  <div className="font-bold">{p.producto}</div>
                  <div>{p.x} unidades · {p.y.toFixed(1)}% margen</div>
                  <div style={{ color: QUADRANT_COLOR[p.cuadrante] }}>{p.cuadrante}</div>
                </div>
              )
            }} />
          <Scatter data={scatter}>
            {scatter.map((s: any, i: number) => (
              <Cell key={i} fill={QUADRANT_COLOR[s.cuadrante]} fillOpacity={0.75} />
            ))}
          </Scatter>
        </ScatterChart>
      </ChartFrame>

      <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
        <div className="p-3 font-bold border-b border-slate-700 flex justify-between">
          <span>Productos {filtro !== 'TODOS' && `— ${filtro}`}</span>
          {filtro !== 'TODOS' && (
            <button onClick={() => setFiltro('TODOS')}
                    className="text-xs text-sky-400">ver todos</button>
          )}
        </div>
        <div className="overflow-x-auto max-h-[560px]">
          <table className="w-full text-sm">
            <thead className="bg-slate-900 sticky top-0">
              <tr className="text-left text-xs text-slate-400">
                <th className="p-2">Producto</th><th className="p-2">Categoría</th>
                <th className="p-2 text-right">Uds</th><th className="p-2 text-right">Venta</th>
                <th className="p-2 text-right">Costo</th><th className="p-2 text-right">Utilidad</th>
                <th className="p-2 text-right">Margen</th><th className="p-2">Cuadrante</th>
              </tr>
            </thead>
            <tbody>
              {prods.map((p: any) => (
                <tr key={p.producto} className="border-t border-slate-700/60 hover:bg-slate-700/40">
                  <td className="p-2">
                    {p.producto}
                    {!p.margen_confiable && (
                      <span title={`Sin costo suficiente: ${(p.cobertura_costo_pct ?? 0).toFixed(0)}% de su venta con costo completo`}
                            className="ml-1 text-amber-400">⚠</span>
                    )}
                  </td>
                  <td className="p-2 text-slate-400 text-xs">{p.categoria}</td>
                  <td className="p-2 text-right font-mono">{p.unidades}</td>
                  <td className="p-2 text-right font-mono">{formatMXN(p.venta_cents)}</td>
                  <td className="p-2 text-right font-mono text-slate-400">
                    {formatMXN(p.costo_cents)}</td>
                  <td className={`p-2 text-right font-mono ${p.utilidad_cents == null ? 'text-slate-500' : 'text-emerald-400'}`}>
                    {formatMXN(p.utilidad_cents)}</td>
                  <td className="p-2 text-right font-mono">
                    {p.margen_pct == null ? '—' : `${p.margen_pct.toFixed(1)}%`}</td>
                  <td className="p-2 text-xs" style={{ color: QUADRANT_COLOR[p.cuadrante] }}>
                    {p.cuadrante === 'SIN_COSTO' ? 'Sin costo' : p.cuadrante}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {d.productos_lentos?.length > 0 && (
        <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
          <div className="p-3 font-bold border-b border-slate-700">
            Productos lentos <span className="text-xs text-slate-500 font-normal">
              (ventana fija de 30 días — vista productos_lentos)</span>
          </div>
          <div className="overflow-x-auto max-h-72">
            <table className="w-full text-sm">
              <thead className="bg-slate-900 sticky top-0">
                <tr className="text-left text-xs text-slate-400">
                  <th className="p-2">Producto</th><th className="p-2">Categoría</th>
                  <th className="p-2 text-right">Precio</th><th className="p-2 text-right">Uds 30d</th>
                  <th className="p-2">Última venta</th><th className="p-2">Diagnóstico</th>
                </tr>
              </thead>
              <tbody>
                {d.productos_lentos.map((p: any, i: number) => (
                  <tr key={i} className="border-t border-slate-700/60">
                    <td className="p-2">{p.producto}</td>
                    <td className="p-2 text-slate-400 text-xs">{p.categoria}</td>
                    <td className="p-2 text-right font-mono">{formatMXN(p.precio_cents)}</td>
                    <td className="p-2 text-right font-mono">{p.unidades_30d}</td>
                    <td className="p-2 text-xs text-slate-400">{p.ultima_venta ?? 'nunca'}</td>
                    <td className="p-2 text-xs text-yellow-400">{p.diagnostico}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}

/* ── Caja (Cash Flow) ────────────────────────────────────────────────────── */
function Caja({ d, loading }: { d: any; loading: boolean }) {
  const { t } = useTranslation()
  if (loading) return <Empty>Cargando…</Empty>
  if (!d) return <Empty>Sin datos.</Empty>
  const r = d.resumen, rec = d.reconciliacion

  const porDia: Record<string, any> = {}
  d.mezcla_diaria.forEach((m: any) => {
    porDia[m.fecha] ??= { fecha: m.fecha.slice(5), CASH: 0, CARD: 0, EXTERNAL: 0 }
    porDia[m.fecha][m.metodo] = pesos(m.monto_cents)
  })

  return (
    <div className="space-y-4">
      <div className={`rounded-xl p-3 border text-sm ${
        rec.diferencia_cents === 0
          ? 'bg-emerald-950/40 border-emerald-800 text-emerald-200'
          : 'bg-red-950/40 border-red-800 text-red-200'}`}>
        <b>Reconciliación:</b> suma de pagos {formatMXN(rec.suma_pagos_cents)} vs. ventas{' '}
        {formatMXN(rec.ventas_tickets_cents)} → diferencia{' '}
        {formatMXN(rec.diferencia_cents)}.{' '}
        {rec.diferencia_cents === 0
          ? 'Cuadra exactamente.'
          : 'No cuadra — hay tickets con montos de pago inconsistentes.'}
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Card title="Ventas efectivo" value={formatMXN(r.efectivo_ventas_cents)} />
        <Card title="Ventas tarjeta" value={formatMXN(r.tarjeta_ventas_cents)} />
        <Card title="Gastos" value={formatMXN(r.gastos_cents)} tone="warn" />
        <Card title="Retiros a caja fuerte" value={formatMXN(r.retiros_cents)} />
        <Card title="Propinas pagadas al personal"
              value={formatMXN(r.propinas_pagadas_cents)} tone="warn"
              sub={`Efectivo ${formatMXN(r.propinas_efectivo_cents)} · Tarjeta ${formatMXN(r.propinas_tarjeta_cents)}`} />
        <Card title="Sesiones OK" value={`${r.sesiones_ok}/${r.sesiones}`} tone="good"
              sub={`${r.sesiones_sobrante} con sobrante`} />
        <Card title="Sesiones con faltante" value={String(r.sesiones_con_faltante)}
              tone={r.sesiones_con_faltante > 0 ? 'bad' : 'good'}
              sub={`Faltante ${formatMXN(r.faltante_total_cents)}`} />
        <Card title="Diferencia acumulada" value={formatMXN(r.diferencia_total_cents)}
              tone={r.diferencia_total_cents < 0 ? 'bad' : 'good'}
              sub={`${r.sesiones} sesiones`} />
      </div>

      <div className="bg-slate-800 border border-slate-700 rounded-xl p-3 text-sm text-slate-300">
        <b>Cómo se calcula el efectivo esperado.</b> Las propinas se pagan al personal{' '}
        <b>en efectivo el mismo día</b>, incluidas las que se dejaron con tarjeta, así que
        salen del cajón:
        <div className="font-mono text-xs mt-2 text-slate-400">
          esperado = fondo + ventas en efectivo + propinas en efectivo − propinas pagadas
          − gastos en efectivo
        </div>
        <div className="text-xs mt-1 text-slate-500">
          Es el mismo cálculo que la pantalla de Caja. Los <b>retiros a caja fuerte</b> se
          muestran como referencia pero no se restan: se registran después del conteo (a veces
          días después), así que restarlos inventaba sobrantes.
        </div>
        <div className="text-xs mt-1 text-slate-500">
          Las propinas en efectivo entran y vuelven a salir, así que se cancelan: el drenaje
          neto del cajón son las propinas de tarjeta ({formatMXN(r.propinas_tarjeta_cents)}).
          Un <b>sobrante</b> del tamaño de las propinas del día normalmente significa que ese
          día no se pagaron.
        </div>
      </div>

      <ChartFrame title="Ventas por método y día">
        <BarChart data={Object.values(porDia)}>
          <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
          <XAxis dataKey="fecha" stroke={C.muted} fontSize={11} />
          <YAxis stroke={C.muted} fontSize={11} />
          <Tooltip {...tooltipStyle} formatter={moneyFmt} />
          <Legend />
          <Bar dataKey="CASH" name="Efectivo" stackId="a" fill={C.profit} />
          <Bar dataKey="CARD" name="Tarjeta" stackId="a" fill={C.sales} />
          <Bar dataKey="EXTERNAL" name="Externo" stackId="a" fill={C.muted} />
        </BarChart>
      </ChartFrame>

      {(d.por_app ?? []).length > 0 && (
        <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
          <div className="p-3 font-bold border-b border-slate-700">{t('delivery.byApp')}</div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-slate-900">
                <tr className="text-left text-xs text-slate-400">
                  <th className="p-2">{t('delivery.app')}</th>
                  <th className="p-2 text-right">{t('delivery.orders')}</th>
                  <th className="p-2 text-right">{t('delivery.menuSales')}</th>
                  <th className="p-2 text-right">{t('delivery.appSales')}</th>
                  <th className="p-2 text-right">{t('delivery.difference')}</th>
                  <th className="p-2 text-right">{t('delivery.missing')}</th>
                </tr>
              </thead>
              <tbody>
                {d.por_app.map((a: any) => (
                  <tr key={a.app} className="border-t border-slate-700">
                    <td className="p-2 font-semibold">{t('delivery.appName.' + a.app)}</td>
                    <td className="p-2 text-right font-mono">{a.pedidos}</td>
                    <td className="p-2 text-right font-mono">{formatMXN(a.ventas_menu_cents)}</td>
                    <td className="p-2 text-right font-mono">{formatMXN(a.total_app_cents)}</td>
                    <td className="p-2 text-right font-mono">{formatMXN(a.diferencia_cents)}</td>
                    <td className={`p-2 text-right font-mono ${a.pedidos_sin_total > 0 ? 'text-amber-300 font-bold bg-amber-900/30' : 'text-slate-500'}`}>
                      {a.pedidos_sin_total}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="p-3 text-xs text-slate-400 border-t border-slate-700">{t('delivery.byAppNote')}</div>
        </div>
      )}

      <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
        <div className="p-3 font-bold border-b border-slate-700">
          Sesiones de caja
          <div className="text-xs text-slate-500 font-normal mt-1">
            La columna <b>Propinas</b> es lo que se pagó al personal desde el cajón (incluye
            las de tarjeta). Ya está descontada del esperado.
          </div>
        </div>
        <div className="overflow-x-auto max-h-[520px]">
          <table className="w-full text-sm">
            <thead className="bg-slate-900 sticky top-0">
              <tr className="text-left text-xs text-slate-400">
                <th className="p-2">Fecha</th><th className="p-2">Abrió / Cerró</th>
                <th className="p-2 text-right">Fondo</th><th className="p-2 text-right">Efectivo</th>
                <th className="p-2 text-right">Propinas</th>
                <th className="p-2 text-right">Gastos</th><th className="p-2 text-right">Retiros</th>
                <th className="p-2 text-right">Esperado</th><th className="p-2 text-right">Contado</th>
                <th className="p-2 text-right">Dif.</th><th className="p-2">Estado</th>
              </tr>
            </thead>
            <tbody>
              {d.sesiones.map((s: any) => (
                <tr key={s.session_id} className="border-t border-slate-700/60 hover:bg-slate-700/40">
                  <td className="p-2 whitespace-nowrap">{s.fecha}</td>
                  <td className="p-2 text-xs text-slate-400">
                    {s.abierta_por ?? '—'} / {s.cerrada_por ?? '—'}</td>
                  <td className="p-2 text-right font-mono">{formatMXN(s.fondo_inicial_cents)}</td>
                  <td className="p-2 text-right font-mono">{formatMXN(s.efectivo_ventas_cents)}</td>
                  <td className="p-2 text-right font-mono text-yellow-400"
                      title={`Efectivo ${formatMXN(s.propinas_efectivo_cents)} + tarjeta ${formatMXN(s.propinas_tarjeta_cents)}`}>
                    −{formatMXN(s.propinas_pagadas_cents)}</td>
                  <td className="p-2 text-right font-mono text-yellow-400">
                    {formatMXN(s.gastos_cents)}</td>
                  <td className="p-2 text-right font-mono">{formatMXN(s.retiros_cents)}</td>
                  <td className="p-2 text-right font-mono">{formatMXN(s.esperado_cents)}</td>
                  <td className="p-2 text-right font-mono">
                    {s.contado_cents == null ? '—' : formatMXN(s.contado_cents)}</td>
                  <td className={`p-2 text-right font-mono ${
                    s.diferencia_cents == null ? '' :
                    s.diferencia_cents < 0 ? 'text-red-400' : 'text-emerald-400'}`}>
                    {s.diferencia_cents == null ? '—' : formatMXN(s.diferencia_cents)}</td>
                  <td className={`p-2 text-xs ${
                    s.diagnostico === 'Faltante grave' ? 'text-red-400'
                    : s.diagnostico === 'Faltante' ? 'text-amber-400'
                    : s.diagnostico === 'OK' ? 'text-emerald-400' : 'text-slate-400'}`}>
                    {s.diagnostico}
                    {s.diagnostico === 'Sobrante'
                     && s.propinas_pagadas_cents > 0
                     && Math.abs(s.diferencia_cents - s.propinas_pagadas_cents) <= 5000 && (
                      <span className="block text-slate-500"
                            title="El sobrante coincide con las propinas del día">
                        ≈ propinas no pagadas
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

/* ── Inventario ──────────────────────────────────────────────────────────── */
function Inventario({ d, loading }: { d: any; loading: boolean }) {
  if (loading) return <Empty>Cargando…</Empty>
  if (!d) return <Empty>Sin datos.</Empty>
  const r = d.resumen
  // Same forecast the Sunday email and the Telegram bot send (batch E3).
  const urgentes = d.compras.filter((c: any) => ['URGENTE', 'COMPRAR', 'MINIMO'].includes(c.estado))
  const LABEL: Record<string, [string, string]> = {
    URGENTE: ['Urgente: se acaba esta semana', 'text-red-400'],
    COMPRAR: ['Comprar para la semana', 'text-amber-400'],
    MINIMO: ['Por tu mínimo de stock', 'text-slate-300'],
  }

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Card title="Insumos activos" value={String(r.insumos)} />
        <Card title="Por comprar" value={String(r.por_comprar)}
              tone={r.por_comprar > 0 ? 'warn' : 'good'} />
        <Card title={`Compra semana ${d.semana ?? ''}`} value={formatMXN(r.costo_compra_estimado_cents)}
              sub={r.sin_costo ? `${r.sin_costo} sin costo registrado` : undefined} />
        <Card title="Merma valorizada 28d" value={formatMXN(r.merma_valorizada_cents)}
              tone={r.merma_valorizada_cents > 0 ? 'bad' : 'good'}
              sub={`${r.insumos_con_merma} insumos`} />
      </div>

      <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
        <div className="p-3 font-bold border-b border-slate-700">
          Compras para la semana {d.semana} <span className="text-xs text-slate-500 font-normal">
            ({d.ventana}) · se envía por correo y Telegram cada domingo</span>
        </div>
        <div className="overflow-x-auto max-h-96">
          <table className="w-full text-sm">
            <thead className="bg-slate-900 sticky top-0">
              <tr className="text-left text-xs text-slate-400">
                <th className="p-2">Producto</th><th className="p-2">Proveedor</th>
                <th className="p-2 text-right">Hay</th><th className="p-2 text-right">Venta/sem</th>
                <th className="p-2 text-right">Cobertura</th>
                <th className="p-2 text-right">Comprar</th><th className="p-2 text-right">Costo est.</th>
                <th className="p-2">Por qué</th>
              </tr>
            </thead>
            <tbody>
              {urgentes.map((c: any, i: number) => (
                <tr key={i} className="border-t border-slate-700/60">
                  <td className="p-2">{c.nombre} <span className="text-xs text-slate-500">
                    {c.unidad}</span>{c.abierto && <div className="text-[11px] text-slate-500">incluye {c.abierto}</div>}</td>
                  <td className="p-2 text-xs text-slate-400">{c.proveedor ?? '—'}</td>
                  <td className="p-2 text-right font-mono">{Number(c.disponible.toFixed(2))}</td>
                  <td className="p-2 text-right font-mono">{Number(c.pronostico.toFixed(1))}</td>
                  <td className="p-2 text-right font-mono">
                    {c.dias_cobertura == null ? '—' : c.dias_cobertura > 365 ? '365+ d' : `${c.dias_cobertura.toFixed(1)}d`}</td>
                  <td className="p-2 text-right font-mono whitespace-nowrap">{c.comprar_txt}</td>
                  <td className="p-2 text-right font-mono">{c.costo_estimado_cents == null ? '—' : formatMXN(c.costo_estimado_cents)}</td>
                  <td className={`p-2 text-xs ${LABEL[c.estado]?.[1] ?? 'text-slate-400'}`}>{LABEL[c.estado]?.[0] ?? c.estado}</td>
                </tr>
              ))}
              {!urgentes.length && (
                <tr><td colSpan={8} className="p-6 text-center text-slate-500">
                  Con lo que hay alcanza para la semana.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {(d.sin_receta?.length > 0 || d.revisar?.length > 0) && (
        <div className="bg-amber-950/30 border border-amber-800 rounded-xl p-3 text-sm space-y-1">
          {d.sin_receta?.length > 0 && <div>⚠️ Se venden sin receta y no cuentan en el pronóstico: {d.sin_receta.join(', ')}.</div>}
          {d.revisar?.length > 0 && <div>🔎 Revisar receta o stock (durarían más de un año): {d.revisar.join(', ')}.</div>}
        </div>
      )}

      <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
        <div className="p-3 font-bold border-b border-slate-700">
          Merma y ajustes
          <div className="text-xs text-slate-500 font-normal mt-1">
            Merma = desperdicio declarado + ajustes netos negativos. Un ajuste positivo es
            inventario encontrado, no perdido, y no cuenta como merma.
          </div>
        </div>
        <div className="overflow-x-auto max-h-96">
          <table className="w-full text-sm">
            <thead className="bg-slate-900 sticky top-0">
              <tr className="text-left text-xs text-slate-400">
                <th className="p-2">Insumo</th><th className="p-2 text-right">Consumo 28d</th>
                <th className="p-2 text-right">Merma</th><th className="p-2 text-right">Ajuste man.</th>
                <th className="p-2 text-right">Ajuste conteo</th>
                <th className="p-2 text-right">Valorizada</th><th className="p-2">Diagnóstico</th>
              </tr>
            </thead>
            <tbody>
              {d.merma.map((m: any, i: number) => (
                <tr key={i} className="border-t border-slate-700/60">
                  <td className="p-2">{m.insumo}</td>
                  <td className="p-2 text-right font-mono">{m.consumo_28d}</td>
                  <td className="p-2 text-right font-mono text-red-400">{m.merma_unidades}</td>
                  <td className="p-2 text-right font-mono">{m.ajuste_manual}</td>
                  <td className="p-2 text-right font-mono">{m.ajuste_conteo}</td>
                  <td className="p-2 text-right font-mono">
                    {formatMXN(m.merma_valorizada_cents)}</td>
                  <td className="p-2 text-xs text-slate-400">{m.diagnostico}</td>
                </tr>
              ))}
              {!d.merma.length && (
                <tr><td colSpan={7} className="p-6 text-center text-slate-500">
                  Sin merma registrada.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

/* ── Costos (COGS remediation worklist) ──────────────────────────────────── */
function Costos({ d, loading }: { d: any; loading: boolean }) {
  const qc = useQueryClient()
  const [draft, setDraft] = useState<Record<string, string>>({})      // price per purchase unit
  const [packDraft, setPackDraft] = useState<Record<string, string>>({})
  const [fixing, setFixing] = useState<any>(null)                     // item being corrected
  const [fixPrice, setFixPrice] = useState('')
  const [fixPack, setFixPack] = useState('1')
  const [fixReason, setFixReason] = useState('')
  const [saving, setSaving] = useState<string | null>(null)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const [preview, setPreview] = useState<any>(null)
  const [restating, setRestating] = useState(false)
  if (loading) return <Empty>Cargando…</Empty>
  if (!d) return <Empty>Sin datos.</Empty>
  const r = d.resumen
  const faltantes = d.insumos.filter((i: any) => !i.tiene_costo)

  const refresh = () => {
    for (const k of ['an-costos', 'an-overview', 'an-rent', 'an-menu', 'an-personal'])
      qc.invalidateQueries({ queryKey: [k] })
  }

  const packOf = (i: any) => packDraft[i.inventory_item_id] ?? String(i.unidades_por_compra ?? 1)

  /** First cost, typed as the price of one purchase unit (the backend divides). */
  const saveCost = async (i: any, reason?: string, price?: string, pack?: string) => {
    const pesosVal = parseFloat(price ?? draft[i.inventory_item_id] ?? '')
    if (!(pesosVal > 0)) { setMsg({ ok: false, text: 'Escribe un costo mayor a $0' }); return false }
    setSaving(i.inventory_item_id); setMsg(null)
    try {
      const res = await client.post(`/inventory/${i.inventory_item_id}/set-cost`, {
        purchase_cost_cents: Math.round(pesosVal * 100),
        pack_size: parseFloat(pack ?? packOf(i)) || 1,
        ...(reason ? { reason } : {}),
      })
      const der = res.data?.derivados ?? []
      const unit = res.data?.item?.unit_cost_cents
      setMsg({ ok: true, text: `${i.insumo}: ${formatUnitCost(unit)} por ${String(i.unidad_base ?? 'unidad').toLowerCase()}`
        + (res.data?.mode === 'CORRECCION' ? ' (corregido)' : '')
        + (der.length ? ` · también ${der.map((x: any) => `${x.name} ${formatUnitCost(x.unit_cost_cents)}`).join(', ')}` : '') })
      setDraft(prev => { const n = { ...prev }; delete n[i.inventory_item_id]; return n })
      setPreview(null)
      refresh()
      return true
    } catch (err: any) {
      setMsg({ ok: false, text: err.response?.data?.message || 'No se pudo guardar' })
      return false
    } finally { setSaving(null) }
  }

  const openFix = (i: any) => {
    setFixing(i); setFixPrice(''); setFixReason('')
    setFixPack(String(i.unidades_por_compra ?? 1))
  }
  const saveFix = async () => {
    if (!fixReason.trim()) { setMsg({ ok: false, text: 'Indica el motivo de la corrección' }); return }
    if (await saveCost(fixing, fixReason.trim(), fixPrice, fixPack)) setFixing(null)
  }

  const loadPreview = async () => {
    setRestating(true); setMsg(null)
    try {
      const res = await client.post('/analytics/restate-costs', { dry_run: true })
      setPreview(res.data.preview)
    } catch (err: any) {
      setMsg({ ok: false, text: err.response?.data?.message || 'No se pudo calcular' })
    } finally { setRestating(false) }
  }

  const applyRestate = async () => {
    setRestating(true)
    try {
      const res = await client.post('/analytics/restate-costs', {})
      setMsg({ ok: true, text: `Histórico recalculado: ${res.data.filas_reexpresadas} registros de costo` })
      setPreview(null)
      refresh()
    } catch (err: any) {
      setMsg({ ok: false, text: err.response?.data?.message || 'No se pudo recalcular' })
    } finally { setRestating(false) }
  }

  const ok = (r.cobertura_pct ?? 0) >= MARGIN_OK_PCT

  return (
    <div className="space-y-4">
      <div className={`rounded-xl p-4 border ${ok
        ? 'bg-slate-800 border-slate-700 text-slate-200'
        : 'bg-amber-950/40 border-amber-700 text-amber-100'}`}>
        <div className="font-bold mb-1">
          {ok ? 'Tus costos están completos' : 'Captura tus costos para ver tu utilidad real'}
        </div>
        <div className="text-sm">
          {r.insumos_sin_costo} de {r.insumos_activos} insumos no tienen costo.{' '}
          {ok ? <>La utilidad ya se muestra en Resumen y Rentabilidad.</> : <>
            Escribe lo que te cuesta cada uno (por la unidad indicada), de arriba hacia abajo:
            los primeros cubren la mayor parte de la venta. Al llegar a {MARGIN_OK_PCT}% de
            cobertura la utilidad aparece sola.</>}
        </div>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Card title="Cobertura de costo" value={`${(r.cobertura_pct ?? 0).toFixed(1)}%`}
              tone={ok ? 'good' : 'warn'}
              sub={`meta ${MARGIN_OK_PCT}% · ${r.lineas_con_costo} de ${r.lineas} líneas completas`} />
        <Card title="Insumos sin costo" value={`${r.insumos_sin_costo}/${r.insumos_activos}`}
              tone={r.insumos_sin_costo ? 'warn' : 'good'} />
        <Card title="Venta expuesta" value={formatMXN(r.venta_expuesta_cents)}
              tone={r.insumos_sin_costo ? 'warn' : 'default'} sub="pasa por insumos sin costo" />
        <Card title="Líneas parciales / sin receta" value={`${r.lineas_parcial} / ${r.lineas_sin_receta}`}
              sub={r.excluidas?.length ? `Excluye ${r.excluidas.join(', ')}` : undefined} />
      </div>

      {msg && (
        <div className={`rounded-lg px-3 py-2 text-sm border ${msg.ok
          ? 'bg-emerald-950/40 border-emerald-700 text-emerald-200'
          : 'bg-red-950/40 border-red-700 text-red-200'}`}>{msg.text}</div>
      )}

      {(d.revisar?.insumos?.length > 0 || d.revisar?.productos_con_perdida?.length > 0) && (
        <div className="bg-slate-800 rounded-xl border border-orange-800 overflow-hidden">
          <div className="p-3 border-b border-slate-700">
            <div className="font-bold text-orange-300">Costos a revisar</div>
            <div className="text-xs text-slate-400">
              Costos que parecen mal capturados. Corregir reemplaza el costo desde hoy (las ventas
              pasadas conservan el suyo) y queda registrado con el motivo.
            </div>
          </div>
          {d.revisar.insumos.map((i: any) => (
            <div key={i.inventory_item_id} className="p-3 border-t border-slate-700/60 text-sm">
              <div className="flex flex-wrap items-center gap-3 justify-between">
                <div>
                  <b>{i.insumo}</b>{' '}
                  <span className="font-mono text-orange-300">{formatUnitCost(i.costo_unitario_exacto_cents)}</span>
                  <span className="text-slate-400"> por {String(i.unidad_base).toLowerCase()}</span>
                  <div className="text-xs text-slate-500">{i.motivo}</div>
                </div>
                {fixing?.inventory_item_id !== i.inventory_item_id && (
                  <button onClick={() => openFix(i)}
                    className="bg-orange-800 hover:bg-orange-700 px-3 py-1 rounded text-xs font-semibold">
                    Corregir costo</button>
                )}
              </div>
              {fixing?.inventory_item_id === i.inventory_item_id && (
                <form className="mt-3 space-y-2" onSubmit={e => { e.preventDefault(); saveFix() }}>
                  <CostEntry pricePesos={fixPrice} onPrice={setFixPrice}
                    packSize={fixPack} onPackSize={i.unidad_compra ? setFixPack : undefined}
                    baseUnitName={i.unidad_base ?? 'unidad'} purchaseUnitName={i.unidad_compra} autoFocus />
                  <input value={fixReason} onChange={e => setFixReason(e.target.value)}
                    placeholder="Motivo (obligatorio), p. ej. se capturó el precio de la caja como unitario"
                    className="w-full bg-slate-700 border border-slate-600 rounded px-2 py-1 text-sm" />
                  <div className="flex gap-2">
                    <button type="submit" disabled={saving === i.inventory_item_id}
                      className="bg-orange-700 hover:bg-orange-600 px-3 py-1 rounded text-xs font-semibold disabled:opacity-50">
                      {saving === i.inventory_item_id ? '…' : 'Guardar corrección'}</button>
                    <button type="button" onClick={() => setFixing(null)}
                      className="text-xs text-slate-400 underline">cancelar</button>
                  </div>
                </form>
              )}
            </div>
          ))}
          {d.revisar.productos_con_perdida.length > 0 && (
            <div className="p-3 border-t border-slate-700/60 text-sm">
              <div className="text-xs text-slate-400 mb-1">
                Productos que costaron más de lo que se vendieron en el periodo (revisa el costo de
                sus insumos o su precio):
              </div>
              {d.revisar.productos_con_perdida.map((p: any) => (
                <div key={p.producto} className="flex justify-between text-xs py-0.5">
                  <span>{p.producto}</span>
                  <span className="font-mono">venta {formatMXN(p.venta_cents)} · costo{' '}
                    <span className="text-red-400">{formatMXN(p.costo_cents)}</span></span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="bg-slate-800 rounded-xl border border-slate-700 p-4">
        <div className="flex flex-wrap items-center gap-3 justify-between">
          <div className="text-sm">
            <div className="font-bold">Recalcular histórico</div>
            <div className="text-slate-400 text-xs max-w-xl">
              Aplica los costos que ya capturaste a las ventas pasadas que quedaron en $0, para
              que los periodos anteriores también muestren utilidad. Es una estimación con el
              costo de hoy, y así se indica en los reportes. No toca ventas que ya tenían costo.
            </div>
          </div>
          {!preview ? (
            <button onClick={loadPreview} disabled={restating}
              className="bg-slate-700 hover:bg-slate-600 px-4 py-2 rounded-lg text-sm disabled:opacity-50">
              {restating ? 'Calculando…' : 'Ver qué cambiaría'}
            </button>
          ) : (
            <div className="flex items-center gap-3 text-sm">
              <span className="text-slate-300">
                {preview.filas
                  ? <>{preview.lineas} ventas recibirán {formatMXN(preview.nuevo_costo_cents)} de costo</>
                  : <>Nada que recalcular todavía: captura costos primero.</>}
              </span>
              {preview.filas > 0 && (
                <button onClick={applyRestate} disabled={restating}
                  className="bg-sky-600 hover:bg-sky-500 px-4 py-2 rounded-lg font-semibold disabled:opacity-50">
                  {restating ? 'Aplicando…' : 'Recalcular'}
                </button>
              )}
              <button onClick={() => setPreview(null)} className="text-slate-400 text-xs underline">cancelar</button>
            </div>
          )}
        </div>
      </div>

      <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
        <div className="p-3 font-bold border-b border-slate-700">
          Costos faltantes — ordenados por venta expuesta
        </div>
        {faltantes.length === 0 ? (
          <div className="p-6 text-center text-emerald-300 text-sm">Todos los insumos activos tienen costo. 🎉</div>
        ) : (
        <div className="overflow-x-auto max-h-[560px]">
          <table className="w-full text-sm">
            <thead className="bg-slate-900 sticky top-0">
              <tr className="text-left text-xs text-slate-400">
                <th className="p-2">#</th><th className="p-2">Insumo</th>
                <th className="p-2">Proveedor</th>
                <th className="p-2 text-right">Venta expuesta</th>
                <th className="p-2">Costo (como lo compras)</th>
              </tr>
            </thead>
            <tbody>
              {faltantes.map((i: any, idx: number) => (
                <tr key={i.inventory_item_id}
                    className={`border-t border-slate-700/60 ${idx < 10 ? 'bg-amber-950/20' : ''}`}>
                  <td className="p-2 text-slate-500 font-mono">{idx + 1}</td>
                  <td className="p-2 font-medium">{i.insumo}
                    <div className="text-xs text-slate-500">{i.categoria}</div></td>
                  <td className="p-2 text-xs text-slate-400">{i.proveedor ?? '—'}</td>
                  <td className="p-2 text-right font-mono text-amber-400">
                    {formatMXN(i.venta_expuesta_cents)}</td>
                  <td className="p-2">
                    <form className="flex items-start gap-2"
                          onSubmit={e => { e.preventDefault(); saveCost(i) }}>
                      <CostEntry compact
                        pricePesos={draft[i.inventory_item_id] ?? ''}
                        onPrice={v => setDraft({ ...draft, [i.inventory_item_id]: v })}
                        packSize={packOf(i)}
                        onPackSize={i.unidad_compra ? (v => setPackDraft({ ...packDraft, [i.inventory_item_id]: v })) : undefined}
                        baseUnitName={i.unidad_base ?? i.unidad ?? 'unidad'}
                        purchaseUnitName={i.unidad_compra} />
                      <button type="submit" disabled={saving === i.inventory_item_id || !draft[i.inventory_item_id]}
                        className="bg-emerald-700 hover:bg-emerald-600 px-3 py-1 rounded text-xs font-semibold disabled:opacity-40">
                        {saving === i.inventory_item_id ? '…' : 'Guardar'}
                      </button>
                    </form>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        )}
      </div>
    </div>
  )
}

/* ── Personal ────────────────────────────────────────────────────────────── */
function Personal({ d, loading }: { d: any; loading: boolean }) {
  if (loading) return <Empty>Cargando…</Empty>
  if (!d) return <Empty>Sin datos.</Empty>

  return (
    <div className="space-y-4">
      <div className="bg-slate-800 border border-slate-700 rounded-xl p-3 text-sm text-slate-300">
        {d.nota}
      </div>

      <ChartFrame title="Ventas y utilidad por empleado">
        <BarChart data={d.empleados.map((e: any) => ({
          empleado: e.empleado, ventas: pesos(e.ventas_cents),
          utilidad: pesosN(e.utilidad_cents),
        }))}>
          <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
          <XAxis dataKey="empleado" stroke={C.muted} fontSize={11} />
          <YAxis stroke={C.muted} fontSize={11} />
          <Tooltip {...tooltipStyle} formatter={moneyFmt} />
          <Legend />
          <Bar dataKey="ventas" name="Ventas" fill={C.sales} />
          <Bar dataKey="utilidad" name="Utilidad" fill={C.profit} />
        </BarChart>
      </ChartFrame>

      <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-slate-900">
            <tr className="text-left text-xs text-slate-400">
              <th className="p-2">Empleado</th><th className="p-2">Rol</th>
              <th className="p-2 text-right">Tickets</th><th className="p-2 text-right">Ventas</th>
              <th className="p-2 text-right">Ticket prom.</th>
              <th className="p-2 text-right">Utilidad</th><th className="p-2 text-right">Propinas</th>
              <th className="p-2 text-right">Descuentos</th>
              <th className="p-2 text-right">Dur. prom.</th>
              <th className="p-2 text-right">Reab.</th><th className="p-2 text-right">Edit.</th>
            </tr>
          </thead>
          <tbody>
            {d.empleados.map((e: any) => (
              <tr key={e.empleado} className="border-t border-slate-700/60 hover:bg-slate-700/40">
                <td className="p-2 font-medium">{e.empleado}</td>
                <td className="p-2 text-xs text-slate-400">{e.rol ?? '—'}</td>
                <td className="p-2 text-right font-mono">{e.tickets}</td>
                <td className="p-2 text-right font-mono">{formatMXN(e.ventas_cents)}</td>
                <td className="p-2 text-right font-mono">{formatMXN(e.ticket_promedio_cents)}</td>
                <td className={`p-2 text-right font-mono ${e.utilidad_cents == null ? 'text-slate-500' : 'text-emerald-400'}`}
                    title={e.utilidad_cents == null
                      ? `Sin costo suficiente: ${(e.cobertura_costo_pct ?? 0).toFixed(0)}% de su venta con costo` : undefined}>
                  {formatMXN(e.utilidad_cents)}</td>
                <td className="p-2 text-right font-mono">{formatMXN(e.propinas_cents)}</td>
                <td className="p-2 text-right font-mono text-yellow-400">
                  {formatMXN(e.descuentos_cents)}</td>
                <td className="p-2 text-right font-mono text-slate-400">
                  {e.duracion_prom_min == null ? '—' : `${e.duracion_prom_min}m`}</td>
                <td className={`p-2 text-right font-mono ${
                  e.reaperturas > 0 ? 'text-amber-400' : 'text-slate-500'}`}>{e.reaperturas}</td>
                <td className={`p-2 text-right font-mono ${
                  e.editados > 0 ? 'text-amber-400' : 'text-slate-500'}`}>{e.editados}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

/* ── Riesgos ─────────────────────────────────────────────────────────────── */
const RISK_LABEL: Record<string, string> = {
  VOID_LINEA: 'Líneas canceladas',
  TICKET_REABIERTO: 'Tickets reabiertos',
  DESCUENTO_MANUAL: 'Descuentos manuales',
  EDITADO_POST_CIERRE: 'Editados tras cierre',
  TICKET_CANCELADO: 'Tickets cancelados con consumo',
  CIERRE_FORZADO: 'Cierres forzados sin cobro',
}
// Types that mean money may have left without being recorded.
const RISK_BAD = new Set(['VOID_LINEA', 'TICKET_CANCELADO', 'CIERRE_FORZADO'])

function Riesgos({ d, loading }: { d: any; loading: boolean }) {
  if (loading) return <Empty>Cargando…</Empty>
  if (!d) return <Empty>Sin datos.</Empty>

  return (
    <div className="space-y-4">
      <div className="bg-slate-800 border border-slate-700 rounded-xl p-3 text-sm text-slate-300">
        Las vistas de venta <b>excluyen</b> las líneas canceladas — correcto para ingresos,
        ciego para riesgo. Esta pestaña es el inverso deliberado.
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        {d.resumen.map((r: any) => (
          <Card key={r.tipo} title={RISK_LABEL[r.tipo] ?? r.tipo}
                value={formatMXN(r.monto_cents)} sub={`${r.eventos} eventos`}
                tone={RISK_BAD.has(r.tipo) ? 'bad' : 'warn'} />
        ))}
      </div>

      <ChartFrame title="Eventos por usuario">
        <BarChart data={Object.values(
          d.por_usuario.reduce((acc: any, r: any) => {
            acc[r.usuario] ??= { usuario: r.usuario }
            acc[r.usuario][r.tipo] = pesos(r.monto_cents)
            return acc
          }, {}))}>
          <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
          <XAxis dataKey="usuario" stroke={C.muted} fontSize={11} />
          <YAxis stroke={C.muted} fontSize={11} />
          <Tooltip {...tooltipStyle} formatter={moneyFmt} />
          <Legend />
          <Bar dataKey="VOID_LINEA" name="Cancelaciones" stackId="a" fill={C.cost} />
          <Bar dataKey="DESCUENTO_MANUAL" name="Descuentos" stackId="a" fill={C.warn} />
          <Bar dataKey="TICKET_REABIERTO" name="Reaperturas" stackId="a" fill={C.accent} />
          <Bar dataKey="EDITADO_POST_CIERRE" name="Ediciones" stackId="a" fill={C.muted} />
          <Bar dataKey="TICKET_CANCELADO" name="Cancelados con consumo" stackId="a" fill="#e11d48" />
          <Bar dataKey="CIERRE_FORZADO" name="Cierres forzados" stackId="a" fill="#f97316" />
        </BarChart>
      </ChartFrame>

      <div className="bg-slate-800 rounded-xl border border-slate-700 overflow-hidden">
        <div className="p-3 font-bold border-b border-slate-700">
          Detalle <span className="text-xs text-slate-500 font-normal">
            (máx. 200, mayor monto primero)</span>
        </div>
        <div className="overflow-x-auto max-h-[560px]">
          <table className="w-full text-sm">
            <thead className="bg-slate-900 sticky top-0">
              <tr className="text-left text-xs text-slate-400">
                <th className="p-2">Tipo</th><th className="p-2">Fecha</th>
                <th className="p-2">Detalle</th><th className="p-2">Motivo</th>
                <th className="p-2">Usuario</th><th className="p-2 text-right">Monto</th>
              </tr>
            </thead>
            <tbody>
              {d.detalle.map((r: any, i: number) => (
                <tr key={i} className="border-t border-slate-700/60 hover:bg-slate-700/40">
                  <td className="p-2 text-xs">{RISK_LABEL[r.tipo] ?? r.tipo}</td>
                  <td className="p-2 text-xs text-slate-400">{r.fecha}</td>
                  <td className="p-2">{r.detalle}</td>
                  <td className="p-2 text-xs text-slate-400">{r.motivo ?? '—'}</td>
                  <td className="p-2 text-xs">{r.usuario ?? '—'}
                    <span className="text-slate-500"> {r.rol ? `(${r.rol})` : ''}</span></td>
                  <td className="p-2 text-right font-mono">{formatMXN(r.monto_cents)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
