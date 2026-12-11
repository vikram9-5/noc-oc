import { Fragment, useEffect, useState } from 'react'
import { Boxes, ChevronDown, ChevronRight } from 'lucide-react'
import { securityApi } from '../api/client'

const SEV = {
  CRITICAL: 'text-white bg-sev-disaster border-sev-disaster',
  HIGH:     'text-sev-high bg-sev-high/10 border-sev-high/30',
  MEDIUM:   'text-[#854a0e] bg-sev-warning/10 border-sev-warning/30',
}
const fmt = s => { try { return new Date(s).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }) } catch { return s } }
const short = s => s.replace(/^docker\.io\//, '')

/** Admin-only: latest daily Trivy scan (running container images + stack config). */
export default function TrivyCard() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(false)
  const [open, setOpen] = useState(null)
  const [showSrc, setShowSrc] = useState(false)
  useEffect(() => {
    const load = () => securityApi.trivy().then(r => { setData(r.data); setErr(false) }).catch(() => setErr(true))
    load(); const t = setInterval(load, 10 * 60 * 1000); return () => clearInterval(t)
  }, [])
  const l = data?.latest
  const ageH = l ? (Date.now() - new Date(l.started).getTime()) / 3600000 : null
  const prev = data?.history?.length > 1 ? data.history[data.history.length - 2] : null
  const delta = k => (prev && l?.ok) ? (l.totals[k] ?? 0) - (prev.totals?.[k] ?? 0) : null
  const src = l?.source
  return (
    <div className="card p-4 md:p-6 min-w-0">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
        <h2 className="inline-flex items-center gap-2 text-base font-semibold text-ink-900">
          <Boxes size={18} className={l?.totals?.CRITICAL ? 'text-red-600' : 'text-emerald-600'} />
          Container &amp; config scan (SAST/SCA): Trivy
        </h2>
        <span className="text-xs text-ink-500">
          {l ? <>Last run {fmt(l.started)} · {Math.round(l.duration_s / 60)} min · Trivy {l.trivy_version || '?'} · {l.images_scanned} images</> : 'Daily, all running images'}
        </span>
      </div>
      {err && <p className="text-sm text-red-700">Could not load scan results.</p>}
      {!err && !l && <p className="text-sm text-ink-500">No scan has run yet. Runs daily at 03:00 (scripts/trivy_scan.sh).</p>}
      {l && !l.ok && <p className="text-sm text-red-700">Last scan FAILED: {l.error}</p>}
      {ageH > 26 && <p className="text-xs text-amber-800 mb-2">Last scan is {Math.round(ageH)} h old; the daily run may have failed.</p>}
      {l?.ok && (
        <>
          <div className="grid grid-cols-3 gap-2 mb-1">
            {['CRITICAL', 'HIGH', 'MEDIUM'].map(k => {
              const dl = delta(k)
              return (
                <div key={k} className={`rounded-xl border px-3 py-2 ${l.totals[k] ? SEV[k] : 'bg-ink-50 border-ink-300 text-ink-500'}`}>
                  <p className="text-2xl font-bold tabular-nums">{l.totals[k]}</p>
                  <p className="text-xs font-semibold capitalize">{k.toLowerCase()}{dl ? <span className="font-normal"> ({dl > 0 ? '+' : ''}{dl})</span> : null}</p>
                  <p className="text-[11px] opacity-80 tabular-nums">{l.fixable[k]} fixable</p>
                </div>
              )
            })}
          </div>
          <p className="text-[11px] text-ink-500 mb-3">CVEs in running container images. "Fixable" = a patched package exists; the rest wait for the vendor.</p>
          {l.images_failed?.length > 0 && <p className="text-xs text-amber-800 mb-2">Could not scan: {l.images_failed.join(', ')}</p>}
          <div className="table-container max-h-80 overflow-y-auto border border-ink-100 rounded-xl">
            <table className="table table-compact">
              <thead><tr><th>Image</th><th className="text-right">Crit</th><th className="text-right">High</th><th className="text-right">Fixable C/H</th></tr></thead>
              <tbody>
                {l.images.map((im, i) => (
                  <Fragment key={im.image}>
                    <tr className="cursor-pointer" onClick={() => setOpen(open === i ? null : i)} title={`${im.image} (${im.os})`}>
                      <td className="max-w-[220px]">
                        <span className="inline-flex items-center gap-1 min-w-0">
                          {open === i ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                          <span className="truncate font-mono text-xs">{short(im.image)}</span>
                          {im.eol && <span className="sev sev-high !px-1.5 !py-0 text-[10px]">EOL OS</span>}
                        </span>
                      </td>
                      <td className={`text-right tabular-nums ${im.counts.CRITICAL ? 'text-red-700 font-semibold' : 'text-ink-500'}`}>{im.counts.CRITICAL}</td>
                      <td className="text-right tabular-nums">{im.counts.HIGH}</td>
                      <td className="text-right tabular-nums">{im.fixable.CRITICAL}/{im.fixable.HIGH}</td>
                    </tr>
                    {open === i && (
                      <tr><td colSpan={4} className="!py-2 bg-ink-50">
                        <p className="text-[11px] text-ink-500 mb-1">{im.os}{im.eol ? ': end-of-life, rebuild on a newer base' : ''}</p>
                        {im.top_fixable.length === 0 ? <p className="text-xs text-ink-500">No fixable critical/high CVEs.</p> :
                          im.top_fixable.map(t => (
                            <p key={t.pkg + t.installed} className="text-xs font-mono truncate" title={t.cves.join(', ')}>
                              <span className={t.severity === 'CRITICAL' ? 'text-red-700' : 'text-sev-high'}>{t.severity[0]}</span> {t.pkg} {t.installed} → {t.fixed} <span className="text-ink-500">{t.cves[0]}</span>
                            </p>))}
                      </td></tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
          {src && (
            <div className="mt-3">
              <button type="button" onClick={() => setShowSrc(s => !s)} className="inline-flex items-center gap-1 text-sm font-medium text-ink-900">
                {showSrc ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                Code &amp; config (Dockerfile, compose, lockfiles): {src.misconfig.CRITICAL + src.misconfig.HIGH} config, {src.dependencies.CRITICAL + src.dependencies.HIGH} dependency issues (critical/high)
              </button>
              {showSrc && (
                <ul className="mt-2 space-y-1">
                  {src.items.length === 0 && <li className="text-xs text-emerald-700">No findings.</li>}
                  {src.items.map((it, k) => (
                    <li key={k} className="text-xs flex gap-2 min-w-0">
                      <span className={`sev ${SEV[it.severity] || ''} !py-0`}>{it.severity}</span>
                      <span className="truncate" title={`${it.target} · ${it.id} · ${it.title}`}><span className="font-mono">{it.target}</span>: {it.title}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}
