import { useEffect, useState } from 'react'
import { incidentsApi } from '../api/client'
import { AlertTriangle, Filter, RefreshCw } from 'lucide-react'

const SEVERITY_BADGE = {
  Disaster: 'badge-red', High: 'badge-red', Average: 'badge-yellow',
  Warning: 'badge-yellow', Information: 'badge-blue', 'Not classified': 'badge-gray',
}

export default function Incidents() {
  const [incidents, setIncidents] = useState([])
  const [loading, setLoading] = useState(true)
  const [days, setDays] = useState(30)
  const [severity, setSeverity] = useState('')
  const [status, setStatus] = useState('')

  const load = async () => {
    setLoading(true)
    try {
      const params = { days }
      if (severity) params.severity = severity
      if (status) params.status = status
      const { data } = await incidentsApi.list(params)
      setIncidents(data)
    } catch { setIncidents([]) }
    setLoading(false)
  }

  useEffect(() => { load() }, [days, severity, status])

  return (
    <div className="space-y-5 animate-fade-in">
      {/* Header */}
      <div className="flex items-start justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <AlertTriangle className="text-amber-400" size={22} /> Incident History
          </h1>
          <p className="text-sm text-slate-500 mt-0.5">{incidents.length} incidents found</p>
        </div>
        <button onClick={load} className="btn-ghost text-sm">
          <RefreshCw size={14} /> Refresh
        </button>
      </div>

      {/* Filters */}
      <div className="card p-4 flex flex-wrap gap-3 items-center">
        <Filter size={14} className="text-slate-500" />
        <select value={days} onChange={e => setDays(+e.target.value)} className="input w-36">
          <option value={7}>Last 7 days</option>
          <option value={30}>Last 30 days</option>
          <option value={90}>Last 90 days</option>
          <option value={365}>Last 365 days</option>
        </select>
        <select value={severity} onChange={e => setSeverity(e.target.value)} className="input w-36">
          <option value="">All Severities</option>
          <option value="Disaster">Disaster</option>
          <option value="High">High</option>
          <option value="Average">Average</option>
          <option value="Warning">Warning</option>
          <option value="Information">Information</option>
        </select>
        <select value={status} onChange={e => setStatus(e.target.value)} className="input w-32">
          <option value="">All Status</option>
          <option value="open">Open</option>
          <option value="resolved">Resolved</option>
        </select>
      </div>

      {/* Table */}
      <div className="card overflow-hidden">
        {loading ? (
          <div className="flex items-center justify-center h-48">
            <div className="animate-spin rounded-full h-8 w-8 border-2 border-brand-500 border-t-transparent" />
          </div>
        ) : incidents.length === 0 ? (
          <div className="text-center py-16">
            <AlertTriangle className="w-10 h-10 text-slate-600 mx-auto mb-3" />
            <p className="text-slate-400">No incidents found for selected filters</p>
          </div>
        ) : (
          <div className="table-container">
            <table className="table">
              <thead>
                <tr>
                  <th>Host</th>
                  <th>Problem</th>
                  <th>Severity</th>
                  <th>Status</th>
                  <th>Last Seen</th>
                  <th>Duration</th>
                  <th>Flaps</th>
                </tr>
              </thead>
              <tbody>
                {incidents.map(i => (
                  <tr key={i.id}>
                    <td className="font-medium text-slate-800 font-mono text-xs">{i.host}</td>
                    <td className="max-w-xs">
                      <span className="text-slate-700" title={i.problem}>
                        {i.problem.length > 60 ? i.problem.slice(0, 60) + '…' : i.problem}
                      </span>
                    </td>
                    <td><span className={SEVERITY_BADGE[i.severity] || 'badge-gray'}>{i.severity}</span></td>
                    <td>
                      <span className={i.status === 'open' ? 'badge-red' : 'badge-green'}>
                        {i.status === 'open' ? '● Open' : '✓ Resolved'}
                      </span>
                    </td>
                    <td className="font-mono text-xs text-slate-400">{i.started_at}</td>
                    <td className="font-mono text-xs text-slate-400">{i.duration || '—'}</td>
                    <td className="font-mono text-xs">
                      {i.occurrences > 1
                        ? <span className="badge-yellow">×{i.occurrences}</span>
                        : <span className="text-slate-400">—</span>}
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
