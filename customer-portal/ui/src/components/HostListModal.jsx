import { useEffect, useMemo, useState } from 'react'
import { X, MapPin, Search } from 'lucide-react'
import { hostsApi } from '../api/client'

const STATUS_BADGE = { up: 'badge-green', down: 'badge-red', unknown: 'badge-yellow' }
const STATUS_LABEL = { up: 'Up', down: 'Down', unknown: 'Unknown' }

export default function HostListModal({ deviceType, initialStatus = 'all', onClose }) {
  const [hosts, setHosts] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(false)
  // Filters start from the card that opened the modal; the Type dropdown can
  // then switch to any other device type, so all hosts are fetched once.
  const [type, setType] = useState(deviceType || 'all')
  const [status, setStatus] = useState(initialStatus)
  const [sort, setSort] = useState({ key: 'status', dir: 1 })
  const [search, setSearch] = useState('')

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(false)
    hostsApi.list(null)
      .then(res => { if (!cancelled) setHosts(res.data) })
      .catch(() => { if (!cancelled) setError(true) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    setType(deviceType || 'all')
    setStatus(initialStatus)
    setSearch('')
  }, [deviceType, initialStatus])

  const types = useMemo(() => [...new Set(hosts.map(h => h.device_type))].sort(), [hosts])
  const ofType = useMemo(() => type === 'all' ? hosts : hosts.filter(h => h.device_type === type), [hosts, type])
  const statusCount = s => ofType.filter(h => h.status === s).length

  const shown = useMemo(() => {
    const q = search.trim().toLowerCase()
    return ofType.filter(h =>
      (status === 'all' || h.status === status) &&
      (!q || h.name.toLowerCase().includes(q) || (h.ip || '').includes(q) || (h.problem || '').toLowerCase().includes(q)))
  }, [ofType, status, search])
  const ORDER = { down: 0, unknown: 1, up: 2 }
  const sorted = useMemo(() => [...shown].sort((a, b) => {
    const x = sort.key === 'status' ? ORDER[a.status] ?? 3 : (a[sort.key] || '')
    const y = sort.key === 'status' ? ORDER[b.status] ?? 3 : (b[sort.key] || '')
    return (typeof x === 'number' ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true })) * sort.dir
  }), [shown, sort])
  const th = (key, label) => (
    <th aria-sort={sort.key === key ? (sort.dir > 0 ? 'ascending' : 'descending') : 'none'}>
      <button type="button" className="uppercase hover:text-ink-900" title={`Sort by ${label}`}
        onClick={() => setSort(s => ({ key, dir: s.key === key ? -s.dir : 1 }))}>
        {label}{sort.key === key ? (sort.dir > 0 ? ' ▲' : ' ▼') : ''}
      </button>
    </th>
  )

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm" onClick={onClose}>
      <div className="card w-full max-w-2xl max-h-[80vh] flex flex-col p-6 animate-slide-up" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between mb-4 shrink-0">
          <h3 className="text-base font-semibold text-slate-800">
            {type === 'all' ? 'All Hosts' : type}
            {!loading && !error && <span className="text-slate-400 font-normal"> ({shown.length})</span>}
          </h3>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-700"><X size={18} /></button>
        </div>

        {!loading && !error && hosts.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 mb-4 shrink-0">
            <select value={status} onChange={e => setStatus(e.target.value)} className="input w-auto py-1.5 text-sm" aria-label="Status">
              <option value="all">All status ({ofType.length})</option>
              <option value="up">Up ({statusCount('up')})</option>
              <option value="down">Down ({statusCount('down')})</option>
              <option value="unknown">Unknown ({statusCount('unknown')})</option>
            </select>
            <select value={type} onChange={e => setType(e.target.value)} className="input w-auto py-1.5 text-sm" aria-label="Device type">
              <option value="all">All types ({hosts.length})</option>
              {types.map(t => (
                <option key={t} value={t}>{t} ({hosts.filter(h => h.device_type === t).length})</option>
              ))}
            </select>
            <div className="relative flex-1 min-w-[160px]">
              <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none" />
              <input
                type="text" value={search} onChange={e => setSearch(e.target.value)}
                placeholder="Search host, IP or problem" className="input w-full py-1.5 pl-8 text-sm"
              />
            </div>
          </div>
        )}

        <div className="overflow-y-auto -mx-6 px-6">
          {loading ? (
            <div className="flex items-center justify-center py-12">
              <div className="animate-spin rounded-full h-8 w-8 border-2 border-brand-500 border-t-transparent" />
            </div>
          ) : error ? (
            <p className="text-sm text-red-500 text-center py-8">Failed to load hosts.</p>
          ) : shown.length === 0 ? (
            <p className="text-sm text-slate-400 text-center py-8">
              {ofType.length === 0 ? 'No hosts in this category.' : 'No hosts match these filters.'}
            </p>
          ) : (
            <div className="table-container">
              <table className="table table-compact">
                <thead>
                  <tr>{th('name', 'Host')}{th('ip', 'IP')}{th('device_type', 'Type')}{th('status', 'Status')}<th>Problem</th></tr>
                </thead>
                <tbody>
                  {sorted.map(h => (
                    <tr key={h.name}>
                      <td className="font-medium text-slate-800 max-w-[220px] truncate" title={h.name}>{h.name}</td>
                      <td className="text-slate-500 text-xs">
                        {h.ip ? <span className="flex items-center gap-1"><MapPin size={10} className="shrink-0" />{h.ip}</span> : '—'}
                      </td>
                      <td className="text-slate-500">{h.device_type}</td>
                      <td><span className={STATUS_BADGE[h.status] || 'badge-gray'}>{STATUS_LABEL[h.status] || h.status}</span></td>
                      <td className="text-slate-500 text-xs truncate max-w-[200px]" title={h.problem || ''}>{h.problem || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
