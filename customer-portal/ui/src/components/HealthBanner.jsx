import { STATUS, slaTone } from '../lib/status'
import { AlertTriangle, HelpCircle, Wrench, Target, Siren, CheckCircle2 } from 'lucide-react'
import { Link } from 'react-router-dom'

const TONE = {
  ok:     'bg-emerald-50 border-emerald-200 text-emerald-800',
  warn:   'bg-amber-50 border-amber-200 text-amber-900',
  breach: 'bg-red-50 border-red-200 text-red-800',
  none:   'bg-ink-50 border-ink-300 text-ink-500',
}

function Chip({ icon: Icon, label, value, cls, onClick, to, title }) {
  const body = (
    <>
      <Icon size={18} className="shrink-0" aria-hidden="true" />
      <span className="text-2xl font-bold tabular-nums leading-none">{value}</span>
      <span className="text-xs font-semibold uppercase tracking-wide">{label}</span>
    </>
  )
  const c = `flex items-center gap-2 px-4 py-3 rounded-xl border min-w-0 transition hover:shadow-md focus:outline-none focus:ring-2 focus:ring-brand-500 ${cls}`
  if (to) return <Link to={to} className={c} title={title}>{body}</Link>
  return <button type="button" onClick={onClick} className={c + ' text-left'} title={title}>{body}</button>
}

/** One-line NOC health summary: what needs attention right now. */
export default function HealthBanner({ stats, slaTarget, onStatus }) {
  const down = stats?.hosts_down ?? 0
  const unknown = stats?.host_status?.unreachable ?? 0
  const maint = stats?.host_status?.maintenance ?? 0
  const problems = stats?.active_problems ?? 0
  const sla = stats?.sla_month
  const tone = slaTone(sla, slaTarget)
  const gap = sla != null && slaTarget != null ? (sla - slaTarget).toFixed(2) : null
  const allGood = down === 0 && problems === 0 && tone === 'ok'
  return (
    <section aria-label="Health summary"
      className={`card p-3 md:p-4 border-l-4 ${down ? 'border-l-red-600' : unknown ? 'border-l-amber-500' : 'border-l-emerald-500'}`}>
      <div className="flex items-center gap-2 mb-3">
        {allGood
          ? <CheckCircle2 size={18} className="text-emerald-600" />
          : <AlertTriangle size={18} className={down ? 'text-red-600' : 'text-amber-600'} />}
        <h2 className="text-sm font-semibold text-ink-900">
          {allGood ? 'All monitored hosts healthy' : down ? `${down} host${down === 1 ? '' : 's'} down: needs attention` : 'Attention: check unknown hosts / SLA'}
        </h2>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-5 gap-2 md:gap-3">
        <Chip icon={AlertTriangle} label="Down" value={down} onClick={() => onStatus('down')} title="Show down hosts"
              cls={down ? `${STATUS.down.bg} ${STATUS.down.border} ${STATUS.down.text}` : TONE.none} />
        <Chip icon={HelpCircle} label="Unknown" value={unknown} onClick={() => onStatus('unknown')} title="Hosts with no availability data"
              cls={unknown ? `${STATUS.unknown.bg} ${STATUS.unknown.border} ${STATUS.unknown.text}` : TONE.none} />
        <Chip icon={Wrench} label="Maintenance" value={maint} onClick={() => onStatus('all')} title="Hosts in a Zabbix maintenance window"
              cls={maint ? `${STATUS.maintenance.bg} ${STATUS.maintenance.border} ${STATUS.maintenance.text}` : TONE.none} />
        <Chip icon={Siren} label="Active incidents" value={problems} to="/incidents" title="Open Zabbix problems"
              cls={problems ? `${STATUS.down.bg} ${STATUS.down.border} ${STATUS.down.text}` : TONE.ok} />
        <Chip icon={Target} label={gap == null ? 'SLA' : `SLA · ${gap > 0 ? '+' : ''}${gap} pt`} value={sla == null ? '—' : `${sla}%`} to="/sla"
              title={`Month-to-date availability vs target ${slaTarget}%`} cls={`${TONE[tone]} col-span-2 md:col-span-1`} />
      </div>
    </section>
  )
}
