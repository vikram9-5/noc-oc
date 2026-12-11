import { useEffect, useState } from 'react'
import { ShieldCheck, ShieldAlert, ChevronDown, ChevronRight } from 'lucide-react'
import { securityApi } from '../api/client'

const RISK = {
  High:          'text-white bg-sev-disaster border-sev-disaster',
  Medium:        'text-sev-high bg-sev-high/10 border-sev-high/30',
  Low:           'text-[#854a0e] bg-sev-warning/10 border-sev-warning/30',
  Informational: 'text-sev-info bg-sev-info/10 border-sev-info/30',
}
const fmt = s => { try { return new Date(s).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }) } catch { return s } }

/** Admin-only: latest scheduled OWASP ZAP baseline scan of the portal. */
export default function DastCard() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(false)
  const [open, setOpen] = useState(null)
  useEffect(() => {
    const load = () => securityApi.dast().then(r => { setData(r.data); setErr(false) }).catch(() => setErr(true))
    load(); const t = setInterval(load, 10 * 60 * 1000); return () => clearInterval(t)
  }, [])
  const l = data?.latest
  const ageH = l ? (Date.now() - new Date(l.started).getTime()) / 3600000 : null
  const stale = ageH != null && ageH > 26
  const prev = data?.history?.length > 1 ? data.history[data.history.length - 2] : null
  const delta = k => prev && l?.ok ? (l.counts[k] ?? 0) - (prev.counts?.[k] ?? 0) : null
  return (
    <div className="card p-4 md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
        <h2 className="inline-flex items-center gap-2 text-base font-semibold text-ink-900">
          {l?.ok && !l.counts.High ? <ShieldCheck size={18} className="text-emerald-600" /> : <ShieldAlert size={18} className="text-amber-600" />}
          Security scan (DAST): {l?.tool || 'OWASP ZAP'}
        </h2>
        <span className="text-xs text-ink-500">
          {l ? <>Last run {fmt(l.started)} · {l.duration_s}s · ZAP {l.zap_version || '?'} · {l.mode}</> : 'Daily, passive scan of the portal'}
        </span>
      </div>
      {err && <p className="text-sm text-red-700">Could not load scan results.</p>}
      {!err && !l && <p className="text-sm text-ink-500">No scan has run yet. Runs daily at 02:30 (scripts/dast_scan.sh).</p>}
      {l && !l.ok && <p className="text-sm text-red-700">Last scan FAILED: {l.error}</p>}
      {stale && <p className="text-xs text-amber-800 mb-2">Last scan is {Math.round(ageH)} h old; the daily run may have failed. Check cron / scripts/dast_scan.sh.</p>}
      {l?.ok && (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mb-4">
            {['High', 'Medium', 'Low', 'Informational'].map(k => {
              const dl = delta(k)
              return (
                <div key={k} className={`rounded-xl border px-3 py-2 ${l.counts[k] ? RISK[k] : 'bg-ink-50 border-ink-300 text-ink-500'}`}>
                  <p className="text-2xl font-bold tabular-nums">{l.counts[k] ?? 0}</p>
                  <p className="text-xs font-semibold">{k}{dl ? <span className="ml-1 font-normal">({dl > 0 ? '+' : ''}{dl} vs previous)</span> : null}</p>
                </div>
              )
            })}
          </div>
          {l.alerts.length === 0 ? <p className="text-sm text-emerald-700">No findings.</p> : (
            <ul className="divide-y divide-ink-100 border border-ink-100 rounded-xl">
              {l.alerts.map((a, i) => (
                <li key={a.id + a.name}>
                  <button type="button" onClick={() => setOpen(open === i ? null : i)}
                    className="w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-ink-50">
                    {open === i ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                    <span className={`sev ${RISK[a.risk]}`}>{a.risk}</span>
                    <span className="text-sm text-ink-900 truncate flex-1" title={a.name}>{a.name}</span>
                    <span className="text-xs text-ink-500 tabular-nums">{a.instances}×</span>
                  </button>
                  {open === i && (
                    <div className="px-9 pb-3 text-xs text-ink-500 space-y-1">
                      {a.urls.map(u => <p key={u} className="font-mono truncate" title={u}>{u}</p>)}
                      {a.solution && <p className="text-ink-700"><b>Fix:</b> {a.solution}</p>}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
          <p className="text-[11px] text-ink-500 mt-2">Target {l.target}. Passive baseline only: no attack payloads are sent. Full report on the server: /var/lib/sysnet-dast/.</p>
        </>
      )}
    </div>
  )
}
