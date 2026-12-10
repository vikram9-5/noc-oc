import { useEffect, useState } from 'react'
import { slaApi } from '../api/client'
import { BarChart3, ChevronDown, Download, Loader2, Search, Ticket } from 'lucide-react'
import toast from 'react-hot-toast'
import { RadialBarChart, RadialBar, ResponsiveContainer, Cell } from 'recharts'

const STATUS_COLOR = {
  excellent: { bar: 'bg-emerald-500', text: 'text-emerald-400', badge: 'badge-green' },
  good:      { bar: 'bg-blue-500',    text: 'text-blue-400',    badge: 'badge-blue'  },
  warning:   { bar: 'bg-amber-500',   text: 'text-amber-400',   badge: 'badge-yellow'},
  critical:  { bar: 'bg-red-500',     text: 'text-red-400',     badge: 'badge-red'   },
}

const PERIOD_TYPES = [
  { key: 'daily', label: 'Daily' },
  { key: 'monthly', label: 'Monthly' },
  { key: 'yearly', label: 'Yearly' },
]

const VIEWS = [
  { key: 'uptime', label: 'Uptime' },
  { key: 'tickets', label: 'Ticket SLA' },
]

const TICKET_STATUS = {
  met:      { badge: 'badge-green',  label: 'Met' },
  breached: { badge: 'badge-red',    label: 'Breached' },
  no_data:  { badge: 'badge-blue',   label: 'No data' },
}

function pad2(n) { return String(n).padStart(2, '0') }

function fmtPct(p) { return p == null ? '—' : `${p.toFixed(2)}%` }

function fmtMin(m) {
  if (m == null) return '—'
  if (m >= 1440) return `${Math.floor(m / 1440)}d ${Math.floor((m % 1440) / 60)}h`
  return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`
}

// Met % against the adherence target: green when it meets it, red when not
function PctCell({ pct, target, met, breached, pending }) {
  const c = pct == null ? 'text-slate-400' : pct >= target ? 'text-emerald-500' : 'text-red-500'
  return (
    <div>
      <p className={`font-mono font-semibold ${c}`}>{fmtPct(pct)}</p>
      <p className="text-xs text-slate-400">{met} met · {breached} late · {pending} open</p>
    </div>
  )
}

const SLA_STATE = {
  breached: { badge: 'badge-red',    label: 'Breached' },
  at_risk:  { badge: 'badge-yellow', label: 'At risk' },
  paused:   { badge: 'badge-gray',   label: 'Paused' },
  on_track: { badge: 'badge-blue',   label: 'On track' },
  met:      { badge: 'badge-green',  label: 'Met' },
}

const DEADLINE_STATE = {
  met:      { c: 'text-emerald-600', label: 'Met' },
  breached: { c: 'text-red-600',     label: 'Breached' },
  due:      { c: 'text-blue-600',    label: 'Running' },
  none:     { c: 'text-slate-400',   label: 'No SLA' },
}

const TICKET_FILTERS = [
  { key: 'all',      label: 'All' },
  { key: 'breached', label: 'Breached', count: 'breached_count' },
  { key: 'at_risk',  label: 'At risk',  count: 'at_risk_count' },
  { key: 'paused',   label: 'Paused',   count: 'paused_count' },
  { key: 'on_track', label: 'On track', count: 'on_track_count' },
  { key: 'met',      label: 'Met',      count: 'met_count' },
]

const PAGE_SIZE = 50

// Zabbix severity names, most severe first
const SEVERITY = {
  Disaster:         'bg-red-600 text-white',
  High:             'bg-orange-500 text-white',
  Average:          'bg-amber-400 text-slate-900',
  Warning:          'bg-yellow-200 text-slate-800',
  Information:      'bg-blue-100 text-blue-800',
  'Not classified': 'bg-slate-200 text-slate-700',
}

function SeverityBadge({ name }) {
  return (
    <span className={`inline-block px-2 py-0.5 rounded text-xs font-semibold ${SEVERITY[name] || SEVERITY['Not classified']}`}>
      {name}
    </span>
  )
}

// One deadline: when it was due, when it happened, and whether that was in time
function DeadlineCell({ due, at, state, minutes, by, auto }) {
  const st = DEADLINE_STATE[state] || DEADLINE_STATE.none
  return (
    <div className="text-xs whitespace-nowrap leading-5">
      <p className="text-slate-500">Due <span className="text-slate-700">{due || '—'}</span></p>
      <p className="text-slate-500">
        {state === 'due' ? 'Not yet' : <>Done <span className="text-slate-700">{at || '—'}</span></>}
        {minutes != null && <span className="text-slate-400"> ({fmtMin(minutes)})</span>}
      </p>
      {by && <p className={auto ? 'text-slate-500' : 'text-slate-700 font-medium'}>by {by}</p>}
      <p className={`font-medium ${st.c}`}>{st.label}</p>
    </div>
  )
}

// Where the ticket stands against its SLA right now
function TimeCell({ t }) {
  if (t.late_by_minutes != null) {
    return <p className="text-xs font-semibold text-red-600 whitespace-nowrap">Late by {fmtMin(t.late_by_minutes)}</p>
  }
  if (t.sla_state === 'paused') {
    return <p className="text-xs text-slate-500 whitespace-nowrap">Clock paused (Pending)</p>
  }
  if (t.due_in_minutes != null) {
    return (
      <p className={`text-xs font-semibold whitespace-nowrap ${t.sla_state === 'at_risk' ? 'text-amber-600' : 'text-blue-600'}`}>
        {fmtMin(t.due_in_minutes)} left
      </p>
    )
  }
  return <p className="text-xs text-emerald-600 whitespace-nowrap">Within SLA</p>
}

function TicketList({ report }) {
  const [filter, setFilter] = useState('all')
  const [severity, setSeverity] = useState('all')
  const [query, setQuery] = useState('')
  const [shown, setShown] = useState(PAGE_SIZE)

  useEffect(() => { setShown(PAGE_SIZE) }, [filter, severity, query, report])

  const q = query.trim().toLowerCase().replace(/^#/, '')
  const list = report.tickets.filter(t =>
    (filter === 'all' || t.sla_state === filter) &&
    (severity === 'all' || t.severity === severity) &&
    (!q || String(t.id).includes(q) || t.title.toLowerCase().includes(q) ||
            (t.assigned_to || '').toLowerCase().includes(q) ||
            (!t.resolved_auto && (t.resolved_by || '').toLowerCase().includes(q))))

  return (
    <div className="card overflow-hidden">
      <div className="px-5 py-4 border-b border-surface-700/50 space-y-3">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <h2 className="text-sm font-semibold text-slate-800">Ticket-wise SLA ({report.tickets.length})</h2>
          <div className="flex gap-2">
            <select value={severity} onChange={e => setSeverity(e.target.value)} className="input w-36 text-sm">
              <option value="all">All severities</option>
              {Object.keys(SEVERITY).filter(n => report.rows.some(r => r.severity === n))
                .map(n => <option key={n} value={n}>{n}</option>)}
            </select>
            <div className="relative">
              <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none" />
              <input value={query} onChange={e => setQuery(e.target.value)} placeholder="Ticket #, title or engineer"
                     className="input w-56 pl-8 text-sm" />
            </div>
          </div>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {TICKET_FILTERS.map(f => (
            <button key={f.key} onClick={() => setFilter(f.key)}
                    className={`px-2.5 py-1 text-xs font-medium rounded-lg border transition-colors ${
                      filter === f.key
                        ? 'bg-brand-500 text-white border-brand-500'
                        : 'border-surface-600/40 text-slate-600 hover:text-slate-800'
                    }`}>
              {f.label} {f.count ? `(${report[f.count]})` : `(${report.tickets.length})`}
            </button>
          ))}
        </div>
      </div>
      {list.length === 0 ? (
        <p className="p-6 text-sm text-slate-500">
          {filter === 'breached' && !q && severity === 'all'
            ? 'No ticket breached its SLA in this period.'
            : 'No tickets match this filter.'}
        </p>
      ) : (
        <div className="table-container">
          <table className="table">
            <thead>
              <tr>
                <th>Ticket</th>
                <th>Severity / SLA</th>
                <th>Status / Assigned to</th>
                <th>Response</th>
                <th>Resolution</th>
                <th>Time</th>
                <th>Last updated</th>
                <th>SLA state</th>
              </tr>
            </thead>
            <tbody>
              {list.slice(0, shown).map(t => {
                const st = SLA_STATE[t.sla_state] || SLA_STATE.on_track
                return (
                  <tr key={t.id}>
                    <td className="max-w-xs">
                      <p className="font-mono text-xs font-semibold text-slate-800">#{t.id}</p>
                      <p className="text-xs text-slate-700 truncate" title={t.title}>{t.title}</p>
                      <p className="text-xs text-slate-400">Opened {t.opened}</p>
                    </td>
                    <td className="text-xs whitespace-nowrap">
                      <SeverityBadge name={t.severity} />
                      <p className="text-slate-400 mt-0.5">{t.sla_tier}</p>
                      <p className="text-slate-500">Response {t.response_sla}</p>
                      <p className="text-slate-500">Resolution {t.resolution_sla}</p>
                    </td>
                    <td className="text-xs whitespace-nowrap">
                      <p className="text-slate-800">{t.status}</p>
                      {t.paused_minutes > 0 && <p className="text-slate-400">Paused {fmtMin(t.paused_minutes)}</p>}
                      <p className={t.assigned_to || t.assigned_group ? 'text-slate-600 mt-1' : 'text-amber-600 mt-1'}>
                        {t.assigned_to || (t.assigned_group ? '' : 'Unassigned')}
                      </p>
                      {t.assigned_group && <p className="text-slate-400">{t.assigned_group}</p>}
                    </td>
                    <td><DeadlineCell due={t.response_due} at={t.responded_at}
                                      state={t.response_state} minutes={t.response_minutes} /></td>
                    <td><DeadlineCell due={t.resolution_due} at={t.resolved_at}
                                      state={t.resolution_state} minutes={t.resolution_minutes}
                                      by={t.resolved_by} auto={t.resolved_auto} /></td>
                    <td><TimeCell t={t} /></td>
                    <td className="text-xs whitespace-nowrap">
                      <p className="text-slate-700">{t.last_updated || '—'}</p>
                      {t.last_updated_by && <p className="text-slate-400">by {t.last_updated_by}</p>}
                    </td>
                    <td><span className={st.badge}>{st.label}</span></td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {list.length > shown && (
        <div className="px-5 py-3 border-t border-surface-700/50 text-center">
          <button onClick={() => setShown(n => n + PAGE_SIZE)} className="text-sm text-brand-500 hover:underline">
            Show more ({list.length - shown} more)
          </button>
        </div>
      )}
    </div>
  )
}

function TicketSLAView({ report }) {
  const overallOk = report.rows.every(r => r.status !== 'breached')
  const states = [
    ['breached', 'Breached', 'text-red-600', 'missed a deadline'],
    ['at_risk', 'At risk', 'text-amber-600', 'over 75% of SLA time used'],
    ['paused', 'Paused', 'text-slate-600', 'Pending, clock stopped'],
    ['on_track', 'On track', 'text-blue-600', 'open, within SLA'],
    ['met', 'Met', 'text-emerald-600', 'resolved within SLA'],
  ]
  return (
    <>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <div className="card p-5">
          <p className="text-slate-500 text-sm">Tickets with SLA — {report.period}</p>
          <p className="text-3xl font-bold font-mono text-slate-900 mt-1">{report.total_tickets}</p>
          {report.no_sla_tickets > 0 && (
            <p className="text-xs text-slate-400 mt-1">{report.no_sla_tickets} older tickets without SLA not counted</p>
          )}
        </div>
        <div className="card p-5">
          <p className="text-slate-500 text-sm">Response met</p>
          <p className={`text-3xl font-bold font-mono mt-1 ${overallOk ? 'text-emerald-500' : 'text-slate-900'}`}>
            {fmtPct(report.overall_response_pct)}
          </p>
        </div>
        <div className="card p-5">
          <p className="text-slate-500 text-sm">Resolution met</p>
          <p className={`text-3xl font-bold font-mono mt-1 ${overallOk ? 'text-emerald-500' : 'text-slate-900'}`}>
            {fmtPct(report.overall_resolution_pct)}
          </p>
        </div>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
        {states.map(([key, label, c, hint]) => (
          <div key={key} className="card p-4">
            <p className="text-xs text-slate-500">{label}</p>
            <p className={`text-2xl font-bold font-mono ${c}`}>{report[`${key}_count`]}</p>
            <p className="text-xs text-slate-400">{hint}</p>
          </div>
        ))}
      </div>

      <div className="card overflow-hidden">
        <div className="px-5 py-4 border-b border-surface-700/50">
          <h2 className="text-sm font-semibold text-slate-800">SLA Adherence by Severity</h2>
        </div>
        <div className="table-container">
          <table className="table">
            <thead>
              <tr>
                <th>Severity</th>
                <th>Targets</th>
                <th>Tickets</th>
                <th>Response met</th>
                <th>Resolution met</th>
                <th>Required</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {report.rows.map(r => {
                const st = TICKET_STATUS[r.status] || TICKET_STATUS.no_data
                return (
                  <tr key={`${r.severity}-${r.sla_tier}`}>
                    <td>
                      <SeverityBadge name={r.severity} />
                      <p className="text-xs text-slate-400 mt-0.5">{r.sla_tier}</p>
                    </td>
                    <td className="text-xs text-slate-500">
                      Response {r.response_target}<br />Resolution {r.resolution_target}
                    </td>
                    <td className="font-mono text-slate-700">{r.tickets}</td>
                    <td><PctCell pct={r.response_pct} target={r.adherence_target} met={r.response_met}
                                 breached={r.response_breached} pending={r.response_pending} /></td>
                    <td><PctCell pct={r.resolution_pct} target={r.adherence_target} met={r.resolution_met}
                                 breached={r.resolution_breached} pending={r.resolution_pending} /></td>
                    <td className="font-mono text-slate-500">≥ {r.adherence_target}%</td>
                    <td><span className={st.badge}>{st.label}</span></td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>

      <TicketList report={report} />

      <p className="text-xs text-slate-400">
        Response = time until the ticket was taken into account; resolution = time until it was solved.
        The SLA clock runs 24x7 and stops while a ticket is Pending. Data as of {report.generated_at}.
      </p>
    </>
  )
}

function UptimeBar({ value }) {
  const c = value >= 99.9 ? 'bg-emerald-500' : value >= 99 ? 'bg-blue-500' : value >= 95 ? 'bg-amber-500' : 'bg-red-500'
  return (
    <div className="flex items-center gap-2">
      <div className="flex-1 h-1.5 bg-surface-700 rounded-full overflow-hidden">
        <div className={`h-full rounded-full ${c} transition-all`} style={{ width: `${Math.min(value, 100)}%` }} />
      </div>
      <span className="font-mono text-xs text-slate-700 w-14 text-right">{value.toFixed(2)}%</span>
    </div>
  )
}

export default function SLA() {
  const now = new Date()
  const today = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`
  const [view, setView] = useState('uptime') // 'uptime' | 'tickets'
  const [periodType, setPeriodType] = useState('monthly')
  const [date, setDate] = useState(today) // daily
  const [month, setMonth] = useState(now.getMonth() + 1)
  const [year, setYear]   = useState(now.getFullYear())
  const [report, setReport] = useState(null)
  const [loading, setLoading] = useState(true)
  const [exporting, setExporting] = useState(null) // 'csv' | 'pdf' while downloading

  const periodParams = () => {
    if (periodType === 'daily') {
      const [y, m, d] = date.split('-').map(Number)
      return { period_type: 'daily', year: y, month: m, day: d }
    }
    if (periodType === 'yearly') return { period_type: 'yearly', year }
    return { period_type: 'monthly', month, year }
  }

  const filenameSuffix = () => {
    if (periodType === 'daily') return date.replaceAll('-', '_')
    if (periodType === 'yearly') return `${year}`
    return `${year}_${pad2(month)}`
  }

  useEffect(() => {
    if (periodType === 'daily' && !date) return // date input cleared
    let stale = false // ignore a slow response after the period was changed again
    const load = async () => {
      setLoading(true)
      try {
        const { data } = await (view === 'tickets' ? slaApi.tickets : slaApi.get)(periodParams())
        if (!stale) setReport(data)
      } catch {
        if (!stale) setReport(null) // don't leave the previous period's numbers on screen
      }
      if (!stale) setLoading(false)
    }
    load()
    return () => { stale = true }
  }, [view, periodType, date, month, year])

  const download = async (format) => {
    setExporting(format)
    try {
      const resp = await (view === 'tickets' ? slaApi.ticketsExport : slaApi.export)(periodParams(), format)
      const mime = format === 'csv' ? 'text/csv' : 'application/pdf'
      const url = URL.createObjectURL(new Blob([resp.data], { type: mime }))
      const a = document.createElement('a')
      const tenant = JSON.parse(localStorage.getItem('user') || '{}')?.tenant?.slug || 'customer'
      a.href = url
      a.download = `${view === 'tickets' ? 'ticket_sla' : 'sla'}_${tenant}_${periodType}_${filenameSuffix()}.${format}`
      a.click()
      URL.revokeObjectURL(url)
      toast.success(`${view === 'tickets' ? 'Ticket SLA' : 'SLA'} ${format.toUpperCase()} downloaded`)
    } catch (err) {
      // Errors arrive as a Blob because of responseType: 'blob'.
      let detail = null
      try { detail = JSON.parse(await err.response?.data?.text())?.detail } catch { }
      toast.error(detail || 'Failed to download the SLA report.')
    }
    setExporting(null)
  }
  const canExport = !loading && report && !report.no_data && !exporting

  const months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']
  const years = [now.getFullYear(), now.getFullYear() - 1, now.getFullYear() - 2]

  const gaugeColor = report?.overall_uptime >= 99.9 ? '#10b981' : report?.overall_uptime >= 99 ? '#3b82f6' : report?.overall_uptime >= 95 ? '#f59e0b' : '#ef4444'

  return (
    <div className="space-y-5 animate-fade-in">
      <div className="flex items-start justify-between flex-wrap gap-3">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <BarChart3 className="text-brand-400" size={22} /> SLA Report
          </h1>
          <p className="text-sm text-slate-500 mt-0.5">
            {view === 'tickets'
              ? `Ticket response and resolution against SLA${report?.generated_at ? ` · data as of ${report.generated_at}` : ''}`
              : 'Uptime performance by host'}
          </p>
          <div className="inline-flex rounded-xl border border-surface-600/40 p-1 bg-surface-700/30 mt-3">
            {VIEWS.map(v => (
              <button
                key={v.key}
                onClick={() => { setReport(null); setView(v.key) }}
                className={`px-3 py-1 text-sm font-medium rounded-lg transition-colors inline-flex items-center gap-1.5 ${
                  view === v.key
                    ? 'bg-brand-500 text-white shadow-sm'
                    : 'text-slate-500 hover:text-slate-700'
                }`}
              >
                {v.key === 'tickets' ? <Ticket size={14} /> : <BarChart3 size={14} />}
                {v.label}
              </button>
            ))}
          </div>
        </div>
        {/* Daily/Monthly/Yearly switch + period selector + downloads */}
        <div className="flex flex-wrap gap-2">
          <div className="inline-flex rounded-xl border border-surface-600/40 p-1 bg-surface-700/30">
            {PERIOD_TYPES.map(pt => (
              <button
                key={pt.key}
                onClick={() => setPeriodType(pt.key)}
                className={`px-3 py-1 text-sm font-medium rounded-lg transition-colors ${
                  periodType === pt.key
                    ? 'bg-brand-500 text-white shadow-sm'
                    : 'text-slate-500 hover:text-slate-700'
                }`}
              >
                {pt.label}
              </button>
            ))}
          </div>
          {periodType === 'daily' && (
            <input type="date" value={date} max={today} onChange={e => setDate(e.target.value)} className="input w-44" />
          )}
          {periodType === 'monthly' && (
            <div className="relative">
              <select value={month} onChange={e => setMonth(+e.target.value)} className="input w-28 pr-8 appearance-none">
                {months.map((m, i) => <option key={i} value={i + 1}>{m}</option>)}
              </select>
              <ChevronDown size={12} className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-500 pointer-events-none" />
            </div>
          )}
          {periodType !== 'daily' && (
          <div className="relative">
            <select value={year} onChange={e => setYear(+e.target.value)} className="input w-24 pr-8 appearance-none">
              {years.map(y => <option key={y} value={y}>{y}</option>)}
            </select>
            <ChevronDown size={12} className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-500 pointer-events-none" />
          </div>
          )}
          {['csv', 'pdf'].map(f => (
            <button key={f} onClick={() => download(f)} disabled={!canExport}
                    className="btn-ghost border border-surface-600 bg-white text-sm disabled:opacity-50 disabled:cursor-not-allowed">
              {exporting === f ? <Loader2 size={15} className="animate-spin" /> : <Download size={15} />}
              {f.toUpperCase()}
            </button>
          ))}
        </div>
      </div>

      {loading ? (
        <div className="flex items-center justify-center h-64">
          <div className="animate-spin rounded-full h-10 w-10 border-2 border-brand-500 border-t-transparent" />
        </div>
      ) : !report ? (
        <div className="card p-10 text-center text-slate-500">Failed to load SLA data</div>
      ) : report.no_data ? (
        <div className="card p-10 text-center">
          <p className="text-sm font-medium text-slate-700">No data for {report.period}</p>
          <p className="text-xs text-slate-500 mt-1">{report.data_warning}</p>
        </div>
      ) : view === 'tickets' ? (
        <>
          {report.data_warning && (
            <div className="flex items-center gap-3 px-5 py-3 rounded-xl bg-amber-50 border border-amber-200">
              <p className="text-xs text-amber-700">{report.data_warning}</p>
            </div>
          )}
          <TicketSLAView report={report} />
        </>
      ) : (
        <>
          {report.data_warning && (
            <div className="flex items-center gap-3 px-5 py-3 rounded-xl bg-amber-50 border border-amber-200">
              <p className="text-xs text-amber-700">{report.data_warning}</p>
            </div>
          )}

          {/* Overall SLA gauge */}
          <div className="card p-6 flex items-center gap-8">
            <div className="w-36 h-36 shrink-0">
              <ResponsiveContainer width="100%" height="100%">
                <RadialBarChart cx="50%" cy="50%" innerRadius="60%" outerRadius="90%"
                  barSize={12} data={[{ value: report.overall_uptime }]} startAngle={210} endAngle={-30}>
                  <RadialBar dataKey="value" cornerRadius={6} background={{ fill: '#1e293b' }}>
                    <Cell fill={gaugeColor} />
                  </RadialBar>
                </RadialBarChart>
              </ResponsiveContainer>
            </div>
            <div>
              <p className="text-slate-500 text-sm mb-1">Overall Uptime — {report.period}</p>
              <p className="text-5xl font-bold font-mono" style={{ color: gaugeColor }}>
                {report.overall_uptime.toFixed(2)}%
              </p>
              <p className="text-sm text-slate-400 mt-2">
                {report.entries.length} host{report.entries.length !== 1 ? 's' : ''} monitored
              </p>
              <div className="flex gap-2 mt-3 flex-wrap">
                {[['excellent', '≥99.9%'], ['good', '99–99.9%'], ['warning', '95–99%'], ['critical', '<95%']].map(([s, lbl]) => (
                  <span key={s} className={STATUS_COLOR[s].badge}>{lbl}</span>
                ))}
              </div>
            </div>
          </div>

          {/* Per-host table */}
          <div className="card overflow-hidden">
            <div className="px-5 py-4 border-b border-surface-700/50">
              <h2 className="text-sm font-semibold text-slate-800">Per-Host Breakdown</h2>
            </div>
            <div className="table-container">
              <table className="table">
                <thead>
                  <tr>
                    <th>Host</th>
                    <th>Uptime</th>
                    <th>Downtime (min)</th>
                    <th>Incidents</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {[...report.entries].sort((a, b) => a.uptime_pct - b.uptime_pct).map((e, i) => {
                    const c = STATUS_COLOR[e.status] || STATUS_COLOR.good
                    return (
                      <tr key={i}>
                        <td className="font-medium text-slate-800 font-mono text-xs">{e.host}</td>
                        <td className="w-56"><UptimeBar value={e.uptime_pct} /></td>
                        <td className={`font-mono ${e.downtime_minutes > 0 ? 'text-amber-400' : 'text-slate-400'}`}>
                          {e.downtime_minutes > 0 ? e.downtime_minutes : '—'}
                        </td>
                        <td className="font-mono text-slate-400">{e.incidents || '—'}</td>
                        <td><span className={c.badge}>{e.status}</span></td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
