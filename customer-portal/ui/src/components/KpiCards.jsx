import { STATUS, pctUp, coverage, slaTone } from '../lib/status'
import { TrendSpark } from './TrendChart'
import { Target, HelpCircle } from 'lucide-react'

const nf = new Intl.NumberFormat('en-IN')

/** Clickable status card for one device type (or all hosts). */
export function StatusCard({ title, icon: Icon, total, up, down, unknown, downSeries, onOpen }) {
  const p = pctUp(up, total)
  const worst = down ? 'down' : unknown ? 'unknown' : 'up'
  return (
    <button type="button" onClick={onOpen}
      className={`card text-left p-4 flex flex-col gap-2 border-t-4 hover:shadow-md focus:outline-none focus:ring-2 focus:ring-brand-500 transition`}
      style={{ borderTopColor: STATUS[worst].hex }} title={`Open ${title} host list`}>
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-medium text-ink-500 truncate" title={title}>{title}</p>
        <Icon size={16} className="text-ink-500 shrink-0" aria-hidden="true" />
      </div>
      <div className="flex items-baseline gap-2">
        <span className="text-3xl font-bold tabular-nums text-ink-900">{nf.format(total)}</span>
        <span className="text-xs text-ink-500">hosts</span>
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs font-medium tabular-nums">
        <span className={STATUS.up.text}>● {up} up</span>
        <span className={down ? STATUS.down.text : 'text-ink-500'}>● {down} down</span>
        <span className={unknown ? STATUS.unknown.text : 'text-ink-500'}>● {unknown} unknown</span>
      </div>
      <div className="flex items-center justify-between text-[11px] text-ink-500">
        <span title="Up % = up ÷ total (unknown counts as not up)">Up {p == null ? '—' : `${p}%`}</span>
        <span>Down, 24 h</span>
      </div>
      <TrendSpark values={downSeries} color={STATUS.down.hex} />
    </button>
  )
}

export function SlaCard({ actual, target, warning }) {
  const tone = slaTone(actual, target)
  const color = { ok: STATUS.up, warn: STATUS.unknown, breach: STATUS.down, none: null }[tone]
  const gap = actual != null && target != null ? actual - target : null
  // allowed downtime this month at target vs what has been used
  const now = new Date(), days = new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate()
  const budgetMin = target != null ? ((100 - target) / 100) * days * 1440 : null
  return (
    <div className="card p-4 flex flex-col gap-2 border-t-4" style={{ borderTopColor: color?.hex || '#d0d5dd' }}>
      <div className="flex items-center justify-between">
        <p className="text-sm font-medium text-ink-500">SLA this month</p>
        <Target size={16} className="text-ink-500" aria-hidden="true" />
      </div>
      <span className={`text-3xl font-bold tabular-nums ${color ? color.text : 'text-ink-500'}`}>{actual == null ? '—' : `${actual}%`}</span>
      <p className="text-xs text-ink-500 tabular-nums">Target {target}%</p>
      {gap != null && (
        <p className={`text-xs font-semibold tabular-nums ${gap >= 0 ? STATUS.up.text : color.text}`}>
          {gap >= 0 ? `Meeting target (+${gap.toFixed(2)} pt)` : `${Math.abs(gap).toFixed(2)} pt below target`}
        </p>
      )}
      {budgetMin != null && <p className="text-[11px] text-ink-500">Allowed downtime at {target}%: {Math.round(budgetMin)} min / month</p>}
      {warning && <p className="text-[11px] text-amber-800" title={warning}>Data note: {warning.length > 60 ? warning.slice(0, 60) + '…' : warning}</p>}
    </div>
  )
}

export function CoverageCard({ total, unknown, onOpen }) {
  const cov = coverage(total, unknown)
  const tone = cov == null ? null : cov >= 95 ? STATUS.up : cov >= 80 ? STATUS.unknown : STATUS.down
  return (
    <button type="button" onClick={onOpen}
      className={`card text-left p-4 flex flex-col gap-2 border-t-4 hover:shadow-md focus:outline-none focus:ring-2 focus:ring-brand-500 ${unknown ? STATUS.unknown.bg : ''}`}
      style={{ borderTopColor: unknown ? STATUS.unknown.hex : STATUS.up.hex }} title="Show hosts with unknown status">
      <div className="flex items-center justify-between">
        <p className="text-sm font-medium text-ink-500">Unknown / coverage</p>
        <HelpCircle size={16} className={unknown ? 'text-amber-600' : 'text-ink-500'} aria-hidden="true" />
      </div>
      <div className="flex items-baseline gap-2">
        <span className={`text-3xl font-bold tabular-nums ${unknown ? STATUS.unknown.text : 'text-ink-900'}`}>{unknown}</span>
        <span className="text-xs text-ink-500">of {total} hosts not reporting</span>
      </div>
      <div>
        <div className="flex justify-between text-xs mb-1">
          <span className="text-ink-500" title="(total − unknown) ÷ total">Monitored coverage</span>
          <span className={`font-semibold tabular-nums ${tone?.text || ''}`}>{cov == null ? '—' : `${cov}%`}</span>
        </div>
        <div className="h-2 rounded-full bg-ink-100 overflow-hidden" role="progressbar" aria-valuenow={cov ?? 0} aria-valuemin={0} aria-valuemax={100}>
          <div className="h-full rounded-full" style={{ width: `${cov ?? 0}%`, background: tone?.hex }} />
        </div>
      </div>
      {unknown > 0 && <p className="text-[11px] text-amber-800">Unknown = no agent/SNMP/ping data. Fix monitoring before trusting Up %.</p>}
    </button>
  )
}
