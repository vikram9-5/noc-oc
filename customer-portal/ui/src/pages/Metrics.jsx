import { useEffect, useMemo, useState } from 'react'
import { metricsApi, hostsApi } from '../api/client'
import { Activity, Cpu, HardDrive, Wifi, CheckCircle2, AlertTriangle, AlertOctagon, Search } from 'lucide-react'
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, Legend
} from 'recharts'
import { format } from 'date-fns'

const PERIODS = [
  { label: '1h', value: '1h' }, { label: '6h', value: '6h' },
  { label: '24h', value: '24h' }, { label: '7d', value: '7d' },
  { label: '30d', value: '30d' },
]

// Fixed categorical order (never cycled/reused past this length) -- a chart
// with more series than this folds the rest into the table below instead of
// repeating colors, which is what made the old all-host chart unreadable
// (17 hosts sharing 6 colors, 3-deep collisions).
const SERIES_COLORS = ['#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4']
const TOP_N = 5

// Status thresholds only make sense for %-based utilization metrics, not
// raw network throughput -- callers pass null to skip the status column.
const STATUS_STEPS = [
  { max: 70, key: 'good', label: 'Normal', color: '#0ca30c', Icon: CheckCircle2 },
  { max: 90, key: 'warning', label: 'High', color: '#fab219', Icon: AlertTriangle },
  { max: Infinity, key: 'critical', label: 'Critical', color: '#d03b3b', Icon: AlertOctagon },
]

function statusFor(value) {
  if (value == null) return null
  return STATUS_STEPS.find(s => value <= s.max)
}

function latestValue(series) {
  const pts = series.data
  for (let i = pts.length - 1; i >= 0; i--) {
    if (pts[i].value != null) return pts[i].value
  }
  return null
}

function StatusBadge({ status }) {
  if (!status) return <span className="text-slate-400 text-xs">—</span>
  const { Icon, color, label } = status
  return (
    <span className="inline-flex items-center gap-1.5 text-xs font-medium" style={{ color }}>
      <Icon size={13} /> {label}
    </span>
  )
}

function MetricSection({ title, icon: Icon, data, unit = '%', hasStatus = true, statusFilter = 'all', filtered = false }) {
  const { chartData, topHosts, ranked } = useMemo(() => {
    if (!data || data.length === 0) return { chartData: [], topHosts: [], ranked: [] }

    // The status filter only means something for %-based sections; network
    // throughput (hasStatus=false) has no Normal/High/Critical.
    const withLatest = data.map(s => ({ ...s, latest: latestValue(s) }))
      .filter(s => !hasStatus || statusFilter === 'all' || statusFor(s.latest)?.key === statusFilter)
    const ranked = [...withLatest].sort((a, b) => (b.latest ?? -Infinity) - (a.latest ?? -Infinity))
    const topHosts = ranked.slice(0, TOP_N)

    const allTs = new Set()
    topHosts.forEach(s => s.data.forEach(p => allTs.add(p.timestamp)))
    const sortedTs = Array.from(allTs).sort((a, b) => a - b)

    const chartData = sortedTs.map(ts => {
      const row = { ts, time: format(new Date(ts * 1000), 'HH:mm') }
      topHosts.forEach(s => {
        const pt = s.data.find(p => p.timestamp === ts)
        row[s.host] = pt ? pt.value : null
      })
      return row
    })

    return { chartData, topHosts, ranked }
  }, [data, hasStatus, statusFilter])

  if (!data || data.length === 0 || ranked.length === 0) {
    return (
      <div className="card p-5">
        <div className="flex items-center gap-2 mb-4">
          <Icon size={16} className="text-slate-400" />
          <h3 className="text-sm font-semibold text-slate-700">{title}</h3>
        </div>
        <div className="h-32 flex items-center justify-center text-slate-500 text-sm">
          {filtered ? 'No hosts match these filters' : 'No metrics data available'}
        </div>
      </div>
    )
  }

  const remaining = ranked.length - topHosts.length

  return (
    <div className="card p-5">
      <div className="flex items-center justify-between mb-1">
        <div className="flex items-center gap-2">
          <Icon size={16} className="text-brand-400" />
          <h3 className="text-sm font-semibold text-slate-800">{title}</h3>
        </div>
        <span className="text-xs text-slate-400">
          Top {topHosts.length} of {ranked.length} host{ranked.length === 1 ? '' : 's'}
          {remaining > 0 ? ` · ${remaining} more in table below` : ''}
        </span>
      </div>

      <ResponsiveContainer width="100%" height={200}>
        <LineChart data={chartData} margin={{ top: 5, right: 10, left: -20, bottom: 5 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#e1e0d9" vertical={false} />
          <XAxis dataKey="time" tick={{ fill: '#898781', fontSize: 10 }} />
          <YAxis tick={{ fill: '#898781', fontSize: 10 }} unit={unit} domain={[0, 'auto']} />
          <Tooltip
            contentStyle={{ background: '#fcfcfb', border: '1px solid #e1e0d9', borderRadius: 10, fontSize: 11 }}
            labelStyle={{ color: '#52514e' }}
            formatter={(v) => [v == null ? '—' : `${v.toFixed(1)}${unit}`, undefined]}
          />
          <Legend wrapperStyle={{ fontSize: 11, color: '#52514e' }} />
          {topHosts.map((s, i) => (
            <Line
              key={s.host} type="monotone" dataKey={s.host}
              stroke={SERIES_COLORS[i]} dot={false}
              strokeWidth={2} connectNulls
            />
          ))}
        </LineChart>
      </ResponsiveContainer>

      {/* All hosts, not just the top N charted above -- this is how the
          remaining series stay visible without turning the chart into an
          unreadable tangle of lines/colors. */}
      <div className="table-container mt-3">
        <table className="table">
          <thead>
            <tr>
              <th>Host</th>
              <th>Current</th>
              {hasStatus && <th>Status</th>}
            </tr>
          </thead>
          <tbody>
            {ranked.map(s => (
              <tr key={s.host}>
                <td className="font-medium text-slate-800">{s.host}</td>
                <td className="font-mono">{s.latest == null ? '—' : `${s.latest.toFixed(1)}${unit}`}</td>
                {hasStatus && <td><StatusBadge status={statusFor(s.latest)} /></td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export default function Metrics() {
  const [period, setPeriod] = useState('24h')
  const [data, setData] = useState({ cpu: [], memory: [], disk: [], network: [] })
  const [loading, setLoading] = useState(true)
  const [hostTypes, setHostTypes] = useState({}) // VM "host" label -> device type
  const [status, setStatus] = useState('all')
  const [type, setType] = useState('all')
  const [search, setSearch] = useState('')

  useEffect(() => {
    // Only feeds the Type dropdown; the page works without it.
    hostsApi.list(null)
      .then(res => setHostTypes(Object.fromEntries(res.data.map(h => [h.host || h.name, { type: h.device_type, name: h.name }]))))
      .catch(() => {})
  }, [])

  const typeOf = host => hostTypes[host]?.type || 'Other'
  const allHosts = useMemo(
    () => [...new Set(Object.values(data).flat().map(s => s.host))],
    [data])
  const types = useMemo(() => {
    const counts = {}
    allHosts.forEach(h => { counts[typeOf(h)] = (counts[typeOf(h)] || 0) + 1 })
    return Object.entries(counts).sort(([a], [b]) => a.localeCompare(b))
  }, [allHosts, hostTypes])
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    const keep = s => (type === 'all' || typeOf(s.host) === type) &&
      (!q || s.host.toLowerCase().includes(q) || (hostTypes[s.host]?.name || '').toLowerCase().includes(q))
    return Object.fromEntries(Object.entries(data).map(([k, series]) => [k, series.filter(keep)]))
  }, [data, type, search, hostTypes])
  const isFiltered = status !== 'all' || type !== 'all' || search.trim() !== ''

  useEffect(() => {
    const load = async () => {
      setLoading(true)
      try {
        const [cpu, mem, disk, net] = await Promise.allSettled([
          metricsApi.cpu(period), metricsApi.memory(period),
          metricsApi.disk(period), metricsApi.network(period),
        ])
        setData({
          cpu:     cpu.status === 'fulfilled'     ? cpu.value.data     : [],
          memory:  mem.status === 'fulfilled'     ? mem.value.data     : [],
          disk:    disk.status === 'fulfilled'    ? disk.value.data    : [],
          network: net.status === 'fulfilled'     ? net.value.data     : [],
        })
      } catch { }
      setLoading(false)
    }
    load()
  }, [period])

  return (
    <div className="space-y-5 animate-fade-in">
      <div className="flex items-start justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <Activity className="text-brand-400" size={22} /> Performance Metrics
          </h1>
          <p className="text-sm text-slate-500 mt-0.5">
            Real-time data from VictoriaMetrics · showing the busiest hosts per chart, full list in each table
          </p>
        </div>
        {/* Period selector */}
        <div className="flex gap-1 card p-1">
          {PERIODS.map(p => (
            <button
              key={p.value}
              onClick={() => setPeriod(p.value)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-all ${
                period === p.value
                  ? 'bg-brand-500 text-white shadow shadow-brand-500/30'
                  : 'text-slate-400 hover:text-slate-800'
              }`}
            >
              {p.label}
            </button>
          ))}
        </div>
      </div>

      {/* Filters -- same idea as the Dashboard's host list popup */}
      {!loading && allHosts.length > 0 && (
        <div className="card p-3 flex flex-wrap items-center gap-2">
          <select value={status} onChange={e => setStatus(e.target.value)} className="input w-auto py-1.5 text-sm" aria-label="Status">
            <option value="all">All status</option>
            {STATUS_STEPS.map(st => <option key={st.key} value={st.key}>{st.label}</option>)}
          </select>
          <select value={type} onChange={e => setType(e.target.value)} className="input w-auto py-1.5 text-sm" aria-label="Device type">
            <option value="all">All types ({allHosts.length})</option>
            {types.map(([t, n]) => <option key={t} value={t}>{t} ({n})</option>)}
          </select>
          <div className="relative flex-1 min-w-[160px]">
            <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none" />
            <input
              type="text" value={search} onChange={e => setSearch(e.target.value)}
              placeholder="Search host" className="input w-full py-1.5 pl-8 text-sm"
            />
          </div>
          {isFiltered && (
            <button onClick={() => { setStatus('all'); setType('all'); setSearch('') }}
                    className="text-xs font-medium text-brand-600 hover:text-brand-700 px-2">
              Clear
            </button>
          )}
          {status !== 'all' && <p className="basis-full text-xs text-slate-400">Status filter applies to CPU, Memory and Disk (Network has no status).</p>}
        </div>
      )}

      {loading ? (
        <div className="flex items-center justify-center h-64">
          <div className="animate-spin rounded-full h-10 w-10 border-2 border-brand-500 border-t-transparent" />
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
          <MetricSection title="CPU Usage" icon={Cpu} data={filtered.cpu} unit="%" statusFilter={status} filtered={isFiltered} />
          <MetricSection title="Memory Usage" icon={Activity} data={filtered.memory} unit="%" statusFilter={status} filtered={isFiltered} />
          <MetricSection title="Disk Usage" icon={HardDrive} data={filtered.disk} unit="%" statusFilter={status} filtered={isFiltered} />
          <MetricSection title="Network RX" icon={Wifi} data={filtered.network} unit=" Mbps" hasStatus={false} filtered={isFiltered} />
        </div>
      )}
    </div>
  )
}
