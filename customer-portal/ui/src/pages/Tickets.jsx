import { useEffect, useState } from 'react'
import { ticketsApi } from '../api/client'
import { Ticket, AlertCircle, Filter } from 'lucide-react'

const STATUS_BADGE = {
  'New': 'badge-blue', 'Processing (assigned)': 'badge-yellow',
  'Processing (planned)': 'badge-yellow', 'Pending': 'badge-gray',
  'Solved': 'badge-green', 'Closed': 'badge-green',
}
const PRIORITY_BADGE = {
  'Very High': 'badge-red', 'Major': 'badge-red',
  'High': 'badge-yellow', 'Medium': 'badge-blue',
  'Low': 'badge-gray', 'Very Low': 'badge-gray',
}

export default function Tickets() {
  const [tickets, setTickets] = useState([])
  const [summary, setSummary] = useState(null)
  const [loading, setLoading] = useState(true)
  const [statusFilter, setStatusFilter] = useState('')

  const load = async () => {
    setLoading(true)
    try {
      const params = { limit: 100 }
      if (statusFilter) params.status = statusFilter
      const { data } = await ticketsApi.list(params)
      setTickets(data)
    } catch { setTickets([]) }
    setLoading(false)
  }

  useEffect(() => { load() }, [statusFilter])

  // Independent of the table above (its status filter/100-row page) and of
  // this page's own render -- same backend call the Dashboard's "Tickets
  // from GLPI" widget makes (glpi.get_ticket_breakdown), so the two pages
  // can no longer show different Open/Pending/Resolved counts for the same
  // GLPI data.
  useEffect(() => {
    ticketsApi.summary().then(({ data }) => setSummary(data)).catch(() => {})
  }, [])

  const slaBreached = tickets.filter(t => t.sla_exceeded).length

  return (
    <div className="space-y-5 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
          <Ticket className="text-brand-400" size={22} /> Ticket Status
        </h1>
        <p className="text-sm text-slate-500 mt-0.5">Support tickets from your GLPI portal</p>
      </div>

      {/* Summary chips -- same counts as the Dashboard's "Tickets from GLPI"
          widget (ticketsApi.summary(), not derived from the table below) */}
      <div className="flex gap-3 flex-wrap">
        <div className="card px-4 py-3 flex items-center gap-2">
          <span className="w-2 h-2 rounded-full bg-blue-400" />
          <span className="text-sm text-slate-700">{summary?.open ?? '—'} Open</span>
        </div>
        <div className="card px-4 py-3 flex items-center gap-2">
          <span className="w-2 h-2 rounded-full bg-amber-400" />
          <span className="text-sm text-slate-700">{summary?.pending ?? '—'} Pending</span>
        </div>
        <div className="card px-4 py-3 flex items-center gap-2">
          <span className="w-2 h-2 rounded-full bg-emerald-400" />
          <span className="text-sm text-slate-700">{summary?.resolved ?? '—'} Resolved</span>
        </div>
        <div className="card px-4 py-3 flex items-center gap-2">
          <span className="w-2 h-2 rounded-full bg-red-400" />
          <span className="text-sm text-slate-700">{summary?.overdue ?? '—'} Overdue</span>
        </div>
        {slaBreached > 0 && (
          <div className="card px-4 py-3 flex items-center gap-2 border-red-500/30 ring-1 ring-red-500/20">
            <AlertCircle size={14} className="text-red-400" />
            <span className="text-sm text-red-300">{slaBreached} SLA Breached</span>
          </div>
        )}
      </div>

      {/* Filter */}
      <div className="card p-4 flex items-center gap-3">
        <Filter size={14} className="text-slate-500" />
        <select value={statusFilter} onChange={e => setStatusFilter(e.target.value)} className="input w-40">
          <option value="">All Tickets</option>
          <option value="open">Open Only</option>
          <option value="closed">Closed Only</option>
        </select>
      </div>

      {/* Table */}
      <div className="card overflow-hidden">
        {loading ? (
          <div className="flex items-center justify-center h-48">
            <div className="animate-spin rounded-full h-8 w-8 border-2 border-brand-500 border-t-transparent" />
          </div>
        ) : tickets.length === 0 ? (
          <div className="text-center py-16">
            <Ticket className="w-10 h-10 text-slate-600 mx-auto mb-3" />
            <p className="text-slate-400">No tickets found</p>
          </div>
        ) : (
          <div className="table-container">
            <table className="table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Title</th>
                  <th>Status</th>
                  <th>Priority</th>
                  <th>Created</th>
                  <th>Resolved</th>
                  <th>SLA</th>
                </tr>
              </thead>
              <tbody>
                {tickets.map(t => (
                  <tr key={t.id}>
                    <td className="font-mono text-xs text-slate-500">#{t.id}</td>
                    <td className="max-w-xs">
                      <span className="text-slate-800 font-medium" title={t.title}>
                        {t.title.length > 50 ? t.title.slice(0, 50) + '…' : t.title}
                      </span>
                    </td>
                    <td><span className={STATUS_BADGE[t.status] || 'badge-gray'}>{t.status}</span></td>
                    <td><span className={PRIORITY_BADGE[t.priority] || 'badge-gray'}>{t.priority}</span></td>
                    <td className="font-mono text-xs text-slate-400">{t.created_at}</td>
                    <td className="font-mono text-xs text-slate-400">{t.resolved_at || '—'}</td>
                    <td>
                      {t.sla_exceeded
                        ? <span className="badge-red">Breached</span>
                        : <span className="badge-green">OK</span>
                      }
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
