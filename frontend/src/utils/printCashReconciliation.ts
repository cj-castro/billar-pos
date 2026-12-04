import { getVenue, venueLogo, formatLocal } from './venue'
import { formatMXN } from './money'

export interface ReconSummary {
  opening_fund_cents: number
  // Absent when a MANAGER closes: sales figures are owner-only (the server omits them).
  total_sales_cents?: number
  cash_sales_cents?: number
  card_sales_cents?: number
  total_tips_cents: number
  cash_tips_cents: number
  card_tips_cents: number
  total_expenses_cents: number
  cash_expenses_cents: number
  tip_payout_cents: number
  // Tips actually paid at close and tips left pending (NULL/absent: closed before
  // pending tips existed, or still open).
  tips_paid_cents?: number | null
  tips_pending_after_cents?: number | null
  // Pending tips of earlier nights included in tip_payout_cents.
  tips_pending_in_cents?: number | null
  // Pending tips the owner paid with cash taken from this drawer before the
  // close. The server subtracts it from expected_cash_cents. Not on the slip.
  tips_debt_paid_from_drawer_cents?: number
  // Cash put into the drawer during the session (safe, owner, other). The
  // server adds it to expected_cash_cents.
  cash_in_cents?: number
  expected_cash_cents: number
  closing_cash_counted_cents: number | null
  cash_over_short_cents: number | null
  ticket_count: number
  expenses: { payee: string; description: string; amount_cents: number; payment_method: string }[]
  // The slip staff sign. floor/bar/kitchen_cents: what each area is to be paid
  // (open) or was paid (closed; adds up to tips_paid_cents). total_cents is
  // their sum (tonight's tips for a close before pending tips existed).
  // *_pending_cents: what each area is still owed after the close (null while
  // open or for an old close).
  tip_distribution: {
    floor_pct: number; bar_pct: number; kitchen_pct: number
    floor_cents: number; bar_cents: number; kitchen_cents: number
    total_cents?: number
    floor_pending_cents?: number | null; bar_pending_cents?: number | null
    kitchen_pending_cents?: number | null; pending_cents?: number | null
  } | null
  // OPEN register, owner only (the server strips them from managers while
  // open). The close pays what the drawer holds, never more than is due:
  // tips_projected_paid_cents is what it would pay, tips_projected_pending_cents
  // what would stay pending, and tip_distribution_projected the slip of that
  // close (each area's estimated pay and pending). Null once closed.
  tips_projected_paid_cents?: number | null
  tips_projected_pending_cents?: number | null
  tip_distribution_projected?: ReconSummary['tip_distribution']
}

const c = formatMXN
function sign(n: number) { return n >= 0 ? `+${c(n)}` : `-${c(Math.abs(n))}` }

type TipDist = NonNullable<ReconSummary['tip_distribution']>

/** True for an OPEN register printed by the owner: the server sent the
 *  projected tips paid, and expected_cash_cents subtracts them, so the corte
 *  must too. A manager (fields absent) and a closed register keep the
 *  printout of before. */
function isProjected(s: ReconSummary): boolean {
  return s.tips_paid_cents == null && s.tips_projected_paid_cents != null
}

/** The slip to print: the projected close for the owner while open (none
 *  when the server sent no projected split: the corte then prints only the
 *  totals), else the server's tip_distribution (to pay while open, paid once
 *  closed). */
function slipDist(s: ReconSummary): TipDist | null {
  return isProjected(s) ? (s.tip_distribution_projected ?? null) : s.tip_distribution
}

/** Total of the tip slip: tips paid (closed), to pay (open), or tonight's tips (old close). */
function slipTotal(s: ReconSummary, td: TipDist): number {
  return td.total_cents ?? s.total_tips_cents
}

function slipTotalLabel(s: ReconSummary): string {
  if (s.tips_paid_cents != null) return 'Total Pagado'
  if (isProjected(s)) return 'Total a Pagar'
  if ((s.tips_pending_in_cents ?? 0) > 0) return 'Total a Pagar'
  return 'Total Propinas'
}

/** True when there is a tip slip worth printing: tips tonight, pending tips
 *  paid, or pending tips left. */
export function hasTipSlip(s: ReconSummary): boolean {
  const td = slipDist(s)
  if (!td) return false
  return s.total_tips_cents > 0 || slipTotal(s, td) > 0 || (td.pending_cents ?? 0) > 0
}

const SHARED_STYLE = `
  * { box-sizing: border-box; margin: 0; padding: 0; }
  @page { size: 48mm auto; margin: 1mm; }
  @media print { body { padding: 0; } .no-print { display: none; } }
  body {
    font-family: 'Courier New', monospace;
    font-size: 11px;
    font-weight: bold;
    width: 46mm;
    padding: 1mm;
    color: #000;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }
  h1 { font-size: 13px; text-align: center; font-weight: 900; margin-bottom: 1mm; }
  .sub { text-align: center; font-size: 10px; font-weight: bold; color: #000; margin-bottom: 2mm; }
  .divider { border-top: 1.5px dashed #000; margin: 2mm 0; }
  .divider-solid { border-top: 2px solid #000; margin: 2mm 0; }
  .section-title { font-size: 10px; text-transform: uppercase; font-weight: 900; margin-bottom: 1mm; }
  .row { display: flex; justify-content: space-between; margin-bottom: 0.5mm; font-size: 11px; font-weight: bold; }
  .row.bold { font-weight: 900; }
  .row.indent { padding-left: 2mm; font-size: 10px; font-weight: bold; color: #000; }
  .total-row { display: flex; justify-content: space-between; font-size: 12px; font-weight: 900; border-top: 2px solid #000; padding-top: 1mm; margin-top: 1mm; margin-bottom: 1mm; }
  .over-short { text-align: center; font-size: 14px; font-weight: 900; border: 3px solid #000; padding: 1mm 2mm; margin: 2mm 0; }
  .tip-role { display: flex; justify-content: space-between; font-size: 11px; font-weight: 900; padding: 1.5mm 0; border-bottom: 1.5px dashed #000; }
  .tip-role .amount { font-size: 14px; }
  .footer { text-align: center; font-size: 10px; font-weight: bold; color: #000; margin-top: 3mm; }
`

function openPrint(html: string): boolean {
  const win = window.open('', '_blank', 'width=360,height=720')
  if (!win) return false
  win.document.write(html)
  win.document.close()
  win.focus()
  win.onload = () => { win.print(); win.close() }
  return true
}

export function printCashReconciliation(summary: ReconSummary, sessionDate: string, closingTime?: string) {
  const s = summary
  const overShortAmt = s.cash_over_short_cents ?? 0
  const overShortLabel = overShortAmt >= 0 ? '▲ SOBRANTE' : '▼ FALTANTE'

  const expenseRows = s.expenses.map(e =>
    `<div class="row indent"><span>${e.payee} – ${e.description}</span><span>-${c(e.amount_cents)}</span></div>`
  ).join('')

  const td = slipDist(s)
  const projected = isProjected(s)
  const pendingLabel = projected ? 'Quedarán pendientes (estimado)' : 'Quedan pendientes'
  const pendRow = (v?: number | null) => (v ?? 0) > 0
    ? `<div class="row indent"><span>&nbsp;&nbsp;pendiente${projected ? ' (est.)' : ''}</span><span>${c(v ?? 0)}</span></div>` : ''
  const tipBlock = td ? `
    <div class="divider"></div>
    <div class="section-title">Reparto de Propinas${projected ? ' (estimado)' : ''}</div>
    <div class="row indent"><span>🏃 Piso / Meseros (${td.floor_pct}%)</span><span>${c(td.floor_cents)}</span></div>
    ${pendRow(td.floor_pending_cents)}
    <div class="row indent"><span>🍹 Barra + Gerente (${td.bar_pct}%)</span><span>${c(td.bar_cents)}</span></div>
    ${pendRow(td.bar_pending_cents)}
    <div class="row indent"><span>🍳 Cocina (${td.kitchen_pct}%)</span><span>${c(td.kitchen_cents)}</span></div>
    ${pendRow(td.kitchen_pending_cents)}
    <div class="total-row"><span>${slipTotalLabel(s)}</span><span>${c(slipTotal(s, td))}</span></div>
    ${(td.pending_cents ?? 0) > 0 ? `<div class="row"><span>${pendingLabel}</span><span>${c(td.pending_cents ?? 0)}</span></div>` : ''}
  ` : ''

  const html = `<!DOCTYPE html><html><head><meta charset="utf-8"/><title>Corte de Caja</title>
<style>${SHARED_STYLE}
  .logo { width: 16mm; height: 16mm; border-radius: 50%; object-fit: cover; display: block; margin: 0 auto 1mm; }
</style></head><body>

  <div style="text-align:center">
    <img src="${venueLogo()}" class="logo" alt="${getVenue().name}" />
    <h1>CORTE DE CAJA</h1>
    <div class="sub">${sessionDate}${closingTime ? ' · ' + closingTime : ''}</div>
    <div class="sub">${s.ticket_count} ticket${s.ticket_count === 1 ? '' : 's'} cerrado${s.ticket_count === 1 ? '' : 's'}</div>
  </div>

  <div class="divider-solid"></div>

  <div class="section-title">Fondo Inicial</div>
  <div class="row bold"><span>Fondo de Apertura</span><span>${c(s.opening_fund_cents)}</span></div>

  ${s.total_sales_cents != null ? `
  <div class="divider"></div>
  <div class="section-title">Ventas por Tipo</div>
  <div class="row indent"><span>💵 Efectivo</span><span>${c(s.cash_sales_cents ?? 0)}</span></div>
  <div class="row indent"><span>💳 Tarjeta</span><span>${c(s.card_sales_cents ?? 0)}</span></div>
  <div class="total-row"><span>Total Ventas</span><span>${c(s.total_sales_cents)}</span></div>
  ` : ''}

  <div class="divider"></div>
  <div class="section-title">Propinas</div>
  <div class="row indent"><span>💵 Propinas Efectivo</span><span>${c(s.cash_tips_cents)}</span></div>
  <div class="row indent"><span>💳 Propinas Tarjeta</span><span>${c(s.card_tips_cents)}</span></div>
  <div class="total-row"><span>Total Propinas</span><span>${c(s.total_tips_cents)}</span></div>

  ${s.expenses.length > 0 ? `
  <div class="divider"></div>
  <div class="section-title">Gastos</div>
  ${expenseRows}
  <div class="total-row"><span>Total Gastos</span><span>-${c(s.total_expenses_cents)}</span></div>
  ` : ''}

  <div class="divider"></div>
  <div class="section-title">Efectivo en Caja</div>
  <div class="row indent"><span>Fondo de Apertura</span><span>${c(s.opening_fund_cents)}</span></div>
  ${s.cash_sales_cents != null ? `<div class="row indent"><span>+ Ventas Efectivo</span><span>${c(s.cash_sales_cents)}</span></div>` : ''}
  <div class="row indent"><span>+ Propinas Efectivo</span><span>${c(s.cash_tips_cents)}</span></div>
  <div class="row indent"><span>- Gastos Efectivo</span><span>-${c(s.cash_expenses_cents)}</span></div>
  ${(s.cash_in_cents ?? 0) > 0 ? `<div class="row indent"><span>+ Entradas de efectivo</span><span>${c(s.cash_in_cents ?? 0)}</span></div>` : ''}
  <div class="row indent"><span>- Pago de Propinas</span><span>-${c(s.tips_paid_cents ?? (projected ? (s.tips_projected_paid_cents ?? 0) : s.tip_payout_cents))}</span></div>
  ${projected && (s.tips_projected_pending_cents ?? 0) > 0 ? `<div class="row indent"><span>Quedarán pendientes (estimado)</span><span>${c(s.tips_projected_pending_cents ?? 0)}</span></div>` : ''}
  ${(s.tips_debt_paid_from_drawer_cents ?? 0) > 0 ? `<div class="row indent"><span>- Propinas pendientes pagadas de la caja</span><span>-${c(s.tips_debt_paid_from_drawer_cents ?? 0)}</span></div>` : ''}
  ${(s.tips_pending_after_cents ?? 0) > 0 ? `<div class="row indent"><span>Quedaron pendientes al cerrar</span><span>${c(s.tips_pending_after_cents ?? 0)}</span></div>` : ''}
  <div class="total-row"><span>Efectivo Esperado</span><span>${c(s.expected_cash_cents)}</span></div>
  ${s.closing_cash_counted_cents != null ? `<div class="total-row"><span>Efectivo Contado</span><span>${c(s.closing_cash_counted_cents)}</span></div>` : ''}

  ${s.cash_over_short_cents != null ? `<div class="over-short">${overShortLabel}: ${sign(overShortAmt)}</div>` : ''}

  ${tipBlock}

  <div class="divider-solid"></div>
  <div class="footer">Impreso ${formatLocal(new Date())}</div>
</body></html>`

  openPrint(html)
}

export function printTipDistribution(summary: ReconSummary, sessionDate: string) {
  const td = slipDist(summary)
  if (!td) return
  const projected = isProjected(summary)

  const html = `<!DOCTYPE html><html><head><meta charset="utf-8"/><title>Reparto de Propinas</title>
<style>${SHARED_STYLE}
  .logo { width: 16mm; height: 16mm; border-radius: 50%; object-fit: cover; display: block; margin: 0 auto 1mm; }
</style></head><body>

  <div style="text-align:center">
    <img src="${venueLogo()}" class="logo" alt="${getVenue().name}" />
    <h1>${getVenue().name.toUpperCase()}</h1>
    <div class="sub">REPARTO DE PROPINAS${projected ? ' (ESTIMADO)' : ''}</div>
    <div class="sub">${sessionDate}</div>
    <div class="sub">Impreso ${formatLocal(new Date())}</div>
  </div>

  <div class="divider-solid"></div>

  <div class="section-title">Propinas</div>
  <div class="row"><span>De la noche</span><span>${c(summary.total_tips_cents)}</span></div>
  ${(summary.tips_pending_in_cents ?? 0) > 0
    ? `<div class="row"><span>Pendientes anteriores</span><span>${c(summary.tips_pending_in_cents ?? 0)}</span></div>` : ''}
  <div class="total-row"><span>${slipTotalLabel(summary).toUpperCase()}</span><span>${c(slipTotal(summary, td))}</span></div>

  <div class="divider"></div>
  <div class="section-title">Reparto</div>

  ${([
    ['🏃 Piso / Meseros', td.floor_pct, td.floor_cents, td.floor_pending_cents],
    ['🍹 Barra + Gerente', td.bar_pct, td.bar_cents, td.bar_pending_cents],
    ['🍳 Cocina', td.kitchen_pct, td.kitchen_cents, td.kitchen_pending_cents],
  ] as [string, number, number, number | null | undefined][]).map(([label, pct, amt, pend]) => `
  <div class="tip-role">
    <span>${label}<br/><small style="font-weight:normal;font-size:8px">${pct}% de propinas</small>${(pend ?? 0) > 0
      ? `<br/><small style="font-weight:normal;font-size:9px">pendiente${projected ? ' (est.)' : ''} ${c(pend ?? 0)}</small>` : ''}</span>
    <span class="amount">${c(amt)}</span>
  </div>`).join('')}

  ${(td.pending_cents ?? 0) > 0 ? `
  <div class="divider"></div>
  <div class="row bold"><span>${projected ? 'Quedarán pendientes (estimado)' : 'Quedan pendientes'}</span><span>${c(td.pending_cents ?? 0)}</span></div>
  <div class="footer" style="margin-top:1mm">Se pagan primero en el próximo cierre.</div>` : ''}

  <div class="divider-solid"></div>
  ${projected ? '' : '<div class="footer">Firmar y confirmar con el gerente</div>'}
</body></html>`

  openPrint(html)
}

// ── Envelope slips (cash handoff count) ────────────────────────────────────
// Both slips go INSIDE the envelope that is dropped in the safe, so the next
// manager's opening count stays blind.

export interface SlipLine { key: string; qty: number }
export interface SlipMeta {
  /** Business date of the session, as shown on the other slips. */
  date: string
  /** Closing time, if known. */
  closedAt?: string
  /** Manager who closed. */
  manager?: string
}

const esc = (v: string) => v.replace(/[&<>"]/g, ch =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[ch] as string))

/** Face value in cents from a denomination key: 'B500' -> 50000, 'C0.50' -> 50. */
function keyCents(key: string): number {
  const v = parseFloat(key.slice(1))
  return Number.isFinite(v) ? Math.round(v * 100) : 0
}

function slipLabel(cents: number): string {
  return cents % 100 === 0 ? c(cents).replace(/[.,]00(?=\D*$)/, '') : c(cents)
}

function slipBody(lines: SlipLine[], totalCents: number): string {
  const rows = [...lines]
    .filter(l => l.qty > 0)
    .sort((a, b) => keyCents(b.key) - keyCents(a.key))
    .map(l => {
      const cents = keyCents(l.key)
      const kind = l.key.startsWith('B') ? 'Billete' : 'Moneda'
      return `<div class="row"><span>${l.qty} × ${slipLabel(cents)} <small>${kind}</small></span><span>${c(l.qty * cents)}</span></div>`
    }).join('')
  return `${rows || '<div class="row indent"><span>Sin efectivo</span><span></span></div>'}
  <div class="total-row"><span>TOTAL</span><span>${c(totalCents)}</span></div>`
}

function slipMetaBlock(meta: SlipMeta): string {
  return `<div class="sub">${esc(meta.date)}${meta.closedAt ? ' · ' + esc(meta.closedAt) : ''}</div>
    ${meta.manager ? `<div class="sub">Gerente: ${esc(meta.manager)}</div>` : ''}`
}

/**
 * One print window with two slips separated by a cut line:
 * "SOBRE #N" (what goes to the safe) and "QUEDA EN CAJA" (what stays in the
 * drawer; also goes inside the envelope). Throws if the browser blocks the
 * window: the caller shows a toast and the close stays done.
 */
export function printEnvelopeSlips(
  envelope: { number: number; declared_cents: number; lines: SlipLine[] },
  drawerLeft: { total_cents: number; lines: SlipLine[] } | null | undefined,
  meta: SlipMeta,
) {
  const left = drawerLeft ? `
  <div class="cut">✂ - - - - - - - - - - - - - -</div>
  <div style="text-align:center">
    <h1>QUEDA EN CAJA</h1>
    <div class="sub">va dentro del sobre #${envelope.number}</div>
    ${slipMetaBlock(meta)}
  </div>
  <div class="divider-solid"></div>
  ${slipBody(drawerLeft.lines, drawerLeft.total_cents)}
  <div class="divider-solid"></div>` : ''

  const html = `<!DOCTYPE html><html><head><meta charset="utf-8"/><title>Sobre #${envelope.number}</title>
<style>${SHARED_STYLE}
  .big { font-size: 26px; font-weight: 900; text-align: center; margin: 1mm 0; }
  .cut { text-align: center; font-size: 10px; margin: 5mm 0; letter-spacing: 1px; }
  small { font-size: 8px; font-weight: normal; }
</style></head><body>
  <div style="text-align:center">
    <h1>SOBRE</h1>
    <div class="big">#${envelope.number}</div>
    ${slipMetaBlock(meta)}
  </div>
  <div class="divider-solid"></div>
  ${slipBody(envelope.lines, envelope.declared_cents)}
  <div class="divider-solid"></div>
  ${left}
  <div class="footer">Impreso ${formatLocal(new Date())}</div>
</body></html>`

  if (!openPrint(html)) throw new Error('POPUP_BLOCKED')
}
