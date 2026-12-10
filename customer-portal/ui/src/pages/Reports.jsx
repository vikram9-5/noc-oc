import { useState } from 'react'
import { reportsApi } from '../api/client'
import { FileText, Download, Loader2, CheckCircle } from 'lucide-react'
import toast from 'react-hot-toast'

const PERIOD_TYPES = [
  { key: 'daily', label: 'Daily' },
  { key: 'monthly', label: 'Monthly' },
  { key: 'yearly', label: 'Yearly' },
]

const MONTHS = ['January','February','March','April','May','June',
                'July','August','September','October','November','December']

function pad2(n) { return String(n).padStart(2, '0') }

export default function Reports() {
  const now = new Date()
  const [periodType, setPeriodType] = useState('monthly')
  const [format, setFormat] = useState('pdf')
  const [date, setDate] = useState(`${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`) // daily
  const [month, setMonth] = useState(now.getMonth() + 1) // monthly
  const [year, setYear] = useState(now.getFullYear())    // monthly + yearly
  const [loading, setLoading] = useState(false)
  const [history, setHistory] = useState([])

  const years = [now.getFullYear(), now.getFullYear() - 1, now.getFullYear() - 2]

  const periodLabel = () => {
    if (periodType === 'daily') {
      const [y, m, d] = date.split('-').map(Number)
      return `${d} ${MONTHS[m - 1]} ${y}`
    }
    if (periodType === 'yearly') return `${year}`
    return `${MONTHS[month - 1]} ${year}`
  }

  const filenameSuffix = () => {
    if (periodType === 'daily') return date.replaceAll('-', '_')
    if (periodType === 'yearly') return `${year}`
    return `${year}_${pad2(month)}`
  }

  const generate = async () => {
    setLoading(true)
    try {
      const params = { period_type: periodType, format }
      if (periodType === 'daily') {
        const [y, m, d] = date.split('-').map(Number)
        Object.assign(params, { year: y, month: m, day: d })
      } else if (periodType === 'yearly') {
        params.year = year
      } else {
        Object.assign(params, { month, year })
      }

      const resp = await reportsApi.generate(params)
      const mime = format === 'csv' ? 'text/csv' : 'application/pdf'
      const url = URL.createObjectURL(new Blob([resp.data], { type: mime }))
      const a = document.createElement('a')
      const tenant = JSON.parse(localStorage.getItem('user') || '{}')?.tenant?.slug || 'report'
      a.href = url
      a.download = `report_${tenant}_${periodType}_${filenameSuffix()}.${format}`
      a.click()
      URL.revokeObjectURL(url)

      const entry = { label: periodLabel(), periodType, format, generatedAt: new Date().toLocaleString() }
      setHistory(prev => [entry, ...prev.slice(0, 9)])
      toast.success(`${format.toUpperCase()} report downloaded!`)
    } catch (err) {
      // A 404 carries the reason (e.g. no monitoring data for that period),
      // but as a Blob because of responseType: 'blob'.
      let detail = null
      try { detail = JSON.parse(await err.response?.data?.text())?.detail } catch { }
      toast.error(detail || 'Failed to generate report. Check that data is available.')
    }
    setLoading(false)
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
          <FileText className="text-brand-400" size={22} /> Reports
        </h1>
        <p className="text-sm text-slate-500 mt-0.5">Generate and download PDF infrastructure reports</p>
      </div>

      {/* Generator */}
      <div className="card p-6">
        <h2 className="text-base font-semibold text-slate-800 mb-4">Generate Report</h2>
        <p className="text-sm text-slate-400 mb-6">
          Select a period and format to generate a full report including SLA table, incident list, and ticket summary.
        </p>

        <div className="flex flex-wrap items-start gap-6 mb-5">
          {/* Period type switch */}
          <div>
            <label className="block text-xs text-slate-500 mb-1.5">Period</label>
            <div className="inline-flex rounded-xl border border-surface-600/40 p-1 bg-surface-700/30">
              {PERIOD_TYPES.map(pt => (
                <button
                  key={pt.key}
                  onClick={() => setPeriodType(pt.key)}
                  className={`px-4 py-1.5 text-sm font-medium rounded-lg transition-colors ${
                    periodType === pt.key
                      ? 'bg-brand-500 text-white shadow-sm'
                      : 'text-slate-500 hover:text-slate-700'
                  }`}
                >
                  {pt.label}
                </button>
              ))}
            </div>
          </div>

          {/* Format switch */}
          <div>
            <label className="block text-xs text-slate-500 mb-1.5">Format</label>
            <div className="inline-flex rounded-xl border border-surface-600/40 p-1 bg-surface-700/30">
              {[{ key: 'pdf', label: 'PDF' }, { key: 'csv', label: 'CSV' }].map(f => (
                <button
                  key={f.key}
                  onClick={() => setFormat(f.key)}
                  className={`px-4 py-1.5 text-sm font-medium rounded-lg transition-colors ${
                    format === f.key
                      ? 'bg-brand-500 text-white shadow-sm'
                      : 'text-slate-500 hover:text-slate-700'
                  }`}
                >
                  {f.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="flex flex-wrap gap-3 items-end">
          {periodType === 'daily' && (
            <div>
              <label className="block text-xs text-slate-500 mb-1.5">Date</label>
              <input
                type="date"
                value={date}
                max={`${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`}
                onChange={e => setDate(e.target.value)}
                className="input w-48"
              />
            </div>
          )}

          {periodType === 'monthly' && (
            <>
              <div>
                <label className="block text-xs text-slate-500 mb-1.5">Month</label>
                <select value={month} onChange={e => setMonth(+e.target.value)} className="input w-40">
                  {MONTHS.map((m, i) => <option key={i} value={i + 1}>{m}</option>)}
                </select>
              </div>
              <div>
                <label className="block text-xs text-slate-500 mb-1.5">Year</label>
                <select value={year} onChange={e => setYear(+e.target.value)} className="input w-28">
                  {years.map(y => <option key={y} value={y}>{y}</option>)}
                </select>
              </div>
            </>
          )}

          {periodType === 'yearly' && (
            <div>
              <label className="block text-xs text-slate-500 mb-1.5">Year</label>
              <select value={year} onChange={e => setYear(+e.target.value)} className="input w-28">
                {years.map(y => <option key={y} value={y}>{y}</option>)}
              </select>
            </div>
          )}

          <button onClick={generate} disabled={loading} className="btn-primary">
            {loading
              ? <><Loader2 size={15} className="animate-spin" /> Generating…</>
              : <><Download size={15} /> Download {format.toUpperCase()}</>
            }
          </button>
        </div>

        {/* What's included */}
        <div className="mt-6 p-4 rounded-xl bg-surface-700/40 border border-surface-600/30">
          <p className="text-xs font-semibold text-slate-400 uppercase tracking-wider mb-3">Report includes</p>
          <ul className="grid grid-cols-2 gap-2">
            {['SLA uptime % per host', 'Downtime events table', 'Incident history (top 20)', 'Ticket summary (top 20)', 'Overall uptime score', 'Company branding'].map(item => (
              <li key={item} className="flex items-center gap-2 text-xs text-slate-400">
                <CheckCircle size={12} className="text-emerald-400 shrink-0" />
                {item}
              </li>
            ))}
          </ul>
        </div>
      </div>

      {/* Download history */}
      {history.length > 0 && (
        <div className="card p-6">
          <h2 className="text-base font-semibold text-slate-800 mb-4">Download History (this session)</h2>
          <div className="space-y-2">
            {history.map((h, i) => (
              <div key={i} className="flex items-center justify-between py-3 px-4 rounded-xl bg-surface-700/30 border border-surface-600/20">
                <div className="flex items-center gap-3">
                  <FileText size={15} className="text-brand-400" />
                  <div>
                    <p className="text-sm font-medium text-slate-800">{h.label} Report</p>
                    <p className="text-xs text-slate-500">Generated {h.generatedAt}</p>
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <span className="badge-gray uppercase">{h.format}</span>
                  <span className="badge-green">Downloaded</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
