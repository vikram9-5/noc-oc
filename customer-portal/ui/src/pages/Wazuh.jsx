import { Fragment, useEffect, useState } from 'react'
import { wazuhApi } from '../api/client'
import {
  ShieldCheck, Server, Network, Loader2, Copy, Download, Trash2, RefreshCw, Plus, X,
  CheckCircle2, AlertTriangle, ExternalLink, Terminal, Info,
} from 'lucide-react'
import toast from 'react-hot-toast'
import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from 'recharts'
import { Activity, Eye } from 'lucide-react'

const SEV = [
  ['critical', 'Critical', 'text-red-600', 'bg-red-50 border-red-200', '12+'],
  ['high', 'High', 'text-orange-600', 'bg-orange-50 border-orange-200', '8–11'],
  ['medium', 'Medium', 'text-amber-600', 'bg-amber-50 border-amber-200', '4–7'],
  ['low', 'Low', 'text-slate-600', 'bg-slate-50 border-slate-200', '3'],
]
function lvlBadge(l) {
  if (l >= 12) return 'badge-red'
  if (l >= 8) return 'badge-yellow'
  return 'badge-blue'
}

function BarList({ title, rows, render, empty = 'Nothing in this period' }) {
  const max = Math.max(1, ...rows.map(r => r.count))
  return (
    <div className="card p-4 space-y-2 min-w-0">
      <h3 className="text-sm font-semibold text-slate-800">{title}</h3>
      {rows.length === 0 && <p className="text-sm text-slate-400 py-4 text-center">{empty}</p>}
      {rows.map((r, i) => (
        <div key={i} className="space-y-1">
          <div className="flex items-center justify-between gap-2 text-sm">
            <div className="min-w-0 truncate">{render(r)}</div>
            <span className="font-semibold text-slate-700 tabular-nums">{r.count}</span>
          </div>
          <div className="h-1.5 rounded bg-slate-100"><div className="h-1.5 rounded bg-brand-500" style={{ width: `${(r.count / max) * 100}%` }} /></div>
        </div>
      ))}
    </div>
  )
}

function Modal({ title, onClose, children, wide }) {
  useEffect(() => {
    const k = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', k); return () => window.removeEventListener('keydown', k)
  }, [onClose])
  return (
    <div className="fixed inset-0 z-50 flex items-start md:items-center justify-center bg-black/40 p-2 md:p-6" onClick={onClose}>
      <div role="dialog" aria-label={title} onClick={e => e.stopPropagation()}
           className={`bg-white rounded-xl shadow-xl w-full ${wide ? 'max-w-6xl' : 'max-w-3xl'} max-h-[94vh] flex flex-col`}>
        <div className="flex items-center justify-between gap-2 px-4 py-3 border-b border-surface-600">
          <h3 className="text-base font-semibold text-slate-800 truncate">{title}</h3>
          <button onClick={onClose} className="btn-ghost p-1.5" aria-label="Close"><X size={18} /></button>
        </div>
        <div className="overflow-auto p-4">{children}</div>
      </div>
    </div>
  )
}

function KV({ k, v, mono }) {
  if (v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length)) return null
  return (
    <div className="grid grid-cols-3 gap-2 py-1.5 border-b border-slate-100 text-sm">
      <span className="text-slate-500">{k}</span>
      <span className={`col-span-2 break-all text-slate-800 ${mono ? 'font-mono text-xs' : ''}`}>{Array.isArray(v) ? v.join(', ') : String(v)}</span>
    </div>
  )
}

function AlertDetail({ alertRef, onClose }) {
  const [a, setA] = useState(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    wazuhApi.securityAlert(alertRef.index, alertRef.id).then(r => setA(r.data)).catch(e => setErr(errMsg(e)))
  }, [alertRef])
  const m = a?.rule?.mitre || {}
  return (
    <Modal title={a ? `Alert: ${a.rule.description}` : 'Alert details'} onClose={onClose}>
      {err && <p className="text-sm text-red-600">{err}</p>}
      {!a && !err && <div className="flex justify-center p-8"><Loader2 className="animate-spin text-brand-500" /></div>}
      {a && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className={`badge ${lvlBadge(a.rule.level)}`}>Level {a.rule.level}</span>
            <span className="badge badge-blue">Rule {a.rule.id}</span>
            <span className="text-sm text-slate-500">{new Date(a.timestamp).toLocaleString()}</span>
          </div>
          <div>
            <h4 className="text-xs font-semibold uppercase text-slate-400 mb-1">What happened</h4>
            <KV k="Alert" v={a.rule.description} />
            <KV k="Device / agent" v={a.source} />
            <KV k="Source IP (from)" v={a.data.srcip} mono />
            <KV k="Destination IP" v={a.data.dstip} mono />
            <KV k="Destination port" v={a.data.dstport} mono />
            <KV k="User" v={a.data.dstuser || a.data.srcuser || a.data.user_name} />
            <KV k="Command" v={a.data.command} mono />
            <KV k="Firewall rule" v={a.data.fw_rule_name} />
            <KV k="Log type" v={[a.data.log_type, a.data.log_component, a.data.log_subtype].filter(Boolean).join(' / ')} />
            <KV k="File" v={a.syscheck?.path} mono />
            <KV k="File event" v={a.syscheck?.event} />
          </div>
          <div>
            <h4 className="text-xs font-semibold uppercase text-slate-400 mb-1">Classification</h4>
            <KV k="MITRE tactic" v={m.tactic} />
            <KV k="MITRE technique" v={(m.technique || []).map((t, i) => `${t}${m.id?.[i] ? ` (${m.id[i]})` : ''}`)} />
            <KV k="Rule groups" v={a.rule.groups} />
            <KV k="Times fired" v={a.rule.firedtimes} />
            <KV k="PCI DSS" v={a.rule.pci_dss} />
            <KV k="NIST 800-53" v={a.rule.nist_800_53} />
            <KV k="GDPR" v={a.rule.gdpr} />
          </div>
          <div>
            <h4 className="text-xs font-semibold uppercase text-slate-400 mb-1">Collected by</h4>
            <KV k="Agent" v={`${a.agent.name || '-'} (${a.agent.id || '-'})`} />
            <KV k="Agent IP" v={a.agent.ip} mono />
            <KV k="Location" v={a.location} mono />
            <KV k="Decoder" v={a.decoder} />
          </div>
          <div>
            <div className="flex items-center justify-between mb-1">
              <h4 className="text-xs font-semibold uppercase text-slate-400">Raw log</h4>
              {a.full_log && <button onClick={() => copy(a.full_log)} className="btn-ghost text-xs"><Copy size={13} /> Copy</button>}
            </div>
            <pre className="text-xs whitespace-pre-wrap break-all bg-slate-50 border border-surface-600 rounded p-3 max-h-64 overflow-auto">{a.full_log || '(no raw log for this alert type)'}</pre>
          </div>
          <details>
            <summary className="text-xs text-slate-500 cursor-pointer">All decoded fields</summary>
            <pre className="text-xs whitespace-pre-wrap break-all bg-slate-50 border border-surface-600 rounded p-3 mt-1 max-h-64 overflow-auto">{JSON.stringify(a.data, null, 2)}</pre>
          </details>
        </div>
      )}
    </Modal>
  )
}

const SEV_LABEL = { all: 'All alerts', critical: 'Critical alerts (level 12+)', high: 'High alerts (level 8–11)', medium: 'Medium alerts (level 4–7)', low: 'Low alerts (level 3)' }

function AlertList({ filter, range, onClose, onView }) {
  const [page, setPage] = useState(1)
  const [q, setQ] = useState('')
  const [qApplied, setQApplied] = useState('')
  const [d, setD] = useState(null)
  const [loading, setLoading] = useState(true)
  const size = 25
  useEffect(() => {
    setLoading(true)
    wazuhApi.securityAlerts({ range, severity: filter.severity || 'all', rule_id: filter.rule_id || '', srcip: filter.srcip || '', q: qApplied, page, size })
      .then(r => setD(r.data)).catch(e => toast.error(errMsg(e))).finally(() => setLoading(false))
  }, [filter, range, page, qApplied])
  const pages = d ? Math.max(1, Math.ceil(Math.min(d.total, 5000) / size)) : 1
  const title = filter.title || SEV_LABEL[filter.severity || 'all']
  return (
    <Modal title={`${title} · last ${range}`} onClose={onClose} wide>
      <form onSubmit={e => { e.preventDefault(); setPage(1); setQApplied(q) }} className="flex flex-wrap gap-2 mb-3">
        <input className="input flex-1 min-w-[200px]" placeholder="Search: IP, device, user, rule text…" value={q} onChange={e => setQ(e.target.value)} />
        <button className="btn-primary text-sm" type="submit">Search</button>
        <span className="text-sm text-slate-500 self-center">{d ? `${d.total} alert(s)` : ''}</span>
      </form>
      {loading && !d && <div className="flex justify-center p-8"><Loader2 className="animate-spin text-brand-500" /></div>}
      {d && d.items.length === 0 && <p className="text-center text-sm text-slate-500 p-8">No alerts match.</p>}
      {d && d.items.length > 0 && (
        <div className="overflow-x-auto border border-surface-600 rounded-lg">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-xs text-slate-500 text-left">
              <tr><th className="px-3 py-2">Time</th><th className="px-3 py-2">Level</th><th className="px-3 py-2">Alert</th><th className="px-3 py-2">Device / agent</th><th className="px-3 py-2">From IP</th><th className="px-3 py-2">User / port</th><th className="px-3 py-2"></th></tr>
            </thead>
            <tbody className={loading ? 'opacity-50' : ''}>
              {d.items.map(a => (
                <tr key={a.id} className="border-t border-surface-600 hover:bg-slate-50">
                  <td className="px-3 py-2 whitespace-nowrap text-slate-500" title={a.timestamp}>{new Date(a.timestamp).toLocaleString(undefined, { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' })}</td>
                  <td className="px-3 py-2"><span className={`badge ${lvlBadge(a.level)}`}>L{a.level}</span></td>
                  <td className="px-3 py-2 text-slate-800 min-w-[260px]">{a.description}<span className="text-xs text-slate-400"> · rule {a.rule_id}</span></td>
                  <td className="px-3 py-2 whitespace-nowrap">{a.source}</td>
                  <td className="px-3 py-2 font-mono whitespace-nowrap">{a.srcip || '—'}</td>
                  <td className="px-3 py-2 whitespace-nowrap">{a.user || (a.dstport ? `port ${a.dstport}` : '—')}</td>
                  <td className="px-3 py-2"><button onClick={() => onView(a)} className="btn-ghost text-xs text-brand-600 whitespace-nowrap"><Eye size={14} /> View</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {d && d.total > size && (
        <div className="flex items-center justify-end gap-2 mt-3 text-sm">
          <button className="btn-ghost" disabled={page <= 1} onClick={() => setPage(p => p - 1)}>Prev</button>
          <span className="text-slate-500">Page {page} / {pages}</span>
          <button className="btn-ghost" disabled={page >= pages} onClick={() => setPage(p => p + 1)}>Next</button>
        </div>
      )}
    </Modal>
  )
}

function SecurityTab() {
  const [range, setRange] = useState('24h')
  const [d, setD] = useState(null)
  const [loading, setLoading] = useState(true)
  const [list, setList] = useState(null)
  const [view, setView] = useState(null)

  const load = () => {
    setLoading(true)
    wazuhApi.security(range).then(r => setD(r.data)).catch(e => toast.error(errMsg(e))).finally(() => setLoading(false))
  }
  useEffect(load, [range])
  useEffect(() => { const t = setInterval(load, 60000); return () => clearInterval(t) }, [range])

  const fmtTick = (t) => {
    const x = new Date(t)
    return range === '24h' ? x.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : x.toLocaleDateString([], { day: '2-digit', month: 'short' })
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-slate-500">Security alerts from all agents and network devices (level 3 and above). Refreshes every minute.</p>
        <div className="flex items-center gap-2">
          {['24h', '7d', '30d'].map(r => (
            <button key={r} onClick={() => setRange(r)} className={`px-3 py-1.5 rounded-lg text-sm font-medium border ${range === r ? 'bg-brand-500 text-white border-brand-500' : 'bg-white text-slate-600 border-surface-600 hover:bg-slate-50'}`}>{r}</button>
          ))}
          <button onClick={load} className="btn-ghost text-sm"><RefreshCw size={14} className={loading ? 'animate-spin' : ''} /></button>
        </div>
      </div>

      {!d && loading && <div className="card p-10 flex justify-center"><Loader2 className="animate-spin text-brand-500" /></div>}
      {d && (<>
        <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
          <button type="button" onClick={() => setList({ severity: 'all' })} className="card p-4 text-left hover:ring-2 hover:ring-brand-200 transition">
            <p className="text-xs text-slate-500 flex items-center gap-1"><Activity size={13} /> Total alerts</p>
            <p className="text-xl font-bold text-slate-800">{d.total}</p>
            <p className="text-xs text-brand-600 mt-1 flex items-center gap-1"><Eye size={12} /> View</p>
          </button>
          {SEV.map(([k, l, c, bg, lv]) => (
            <button type="button" key={k} onClick={() => setList({ severity: k })} disabled={!d.severity[k]}
                    className={`card p-4 border text-left transition ${d.severity[k] && k !== 'low' ? bg : ''} ${d.severity[k] ? 'hover:ring-2 hover:ring-brand-200' : 'opacity-70 cursor-default'}`}>
              <p className="text-xs text-slate-500">{l} <span className="text-slate-400">(level {lv})</span></p>
              <p className={`text-xl font-bold ${c}`}>{d.severity[k]}</p>
              {d.severity[k] > 0 && <p className="text-xs text-brand-600 mt-1 flex items-center gap-1"><Eye size={12} /> View</p>}
            </button>
          ))}
        </div>

        <div className="card p-4">
          <h3 className="text-sm font-semibold text-slate-800 mb-2">Alert trend</h3>
          <div style={{ width: '100%', height: 220 }}>
            <ResponsiveContainer>
              <AreaChart data={d.trend} margin={{ top: 5, right: 10, left: -20, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef0f4" />
                <XAxis dataKey="t" tickFormatter={fmtTick} tick={{ fontSize: 11 }} minTickGap={24} />
                <YAxis tick={{ fontSize: 11 }} allowDecimals={false} />
                <Tooltip labelFormatter={(t) => new Date(t).toLocaleString()} />
                <Area type="monotone" dataKey="total" name="All" stroke="#3c3fc4" fill="#3c3fc4" fillOpacity={0.12} isAnimationActive={false} />
                <Area type="monotone" dataKey="high" name="High" stroke="#ea580c" fill="#ea580c" fillOpacity={0.15} isAnimationActive={false} />
                <Area type="monotone" dataKey="critical" name="Critical" stroke="#dc2626" fill="#dc2626" fillOpacity={0.25} isAnimationActive={false} />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <BarList title="Top alerts (click to view)" rows={d.top_rules} render={r => (
            <button type="button" onClick={() => setList({ rule_id: r.id, title: r.description })} className="text-left hover:text-brand-600 hover:underline" title={r.description}>
              <span className={`badge ${lvlBadge(r.level)} mr-2`}>L{r.level}</span>{r.description}</button>)} />
          <BarList title="Top source IPs (click to view)" rows={d.top_srcip} render={r => (
            <button type="button" onClick={() => setList({ srcip: r.ip, title: `Alerts from ${r.ip}` })} className="text-left hover:text-brand-600 hover:underline" title={r.rule}>
              <span className="font-mono">{r.ip}</span> <span className="text-xs text-slate-400">— {r.rule}</span></button>)} />
          <BarList title="Alerts by device / agent" rows={d.sources} render={r => (
            <span>{r.kind === 'device' ? <Network size={13} className="inline mr-1 text-slate-400" /> : <Server size={13} className="inline mr-1 text-slate-400" />}
              {r.name}{r.ip && r.ip !== r.name && <span className="text-xs text-slate-400 font-mono"> ({r.ip})</span>}
              {r.critical > 0 && <span className="badge badge-red ml-2">{r.critical} critical</span>}</span>)} />
          <BarList title="MITRE ATT&CK tactics" rows={d.tactics} render={r => r.name} empty="No MITRE-mapped alerts" />
        </div>

        <div className="card overflow-hidden">
          <div className="px-4 py-3 border-b border-surface-600 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-800">Latest high-severity alerts (level 8+)</h3>
            <span className="text-xs text-slate-400">{d.recent.length} shown</span>
          </div>
          {d.recent.length === 0 ? (
            <p className="p-8 text-center text-sm text-emerald-700 flex items-center justify-center gap-2"><CheckCircle2 size={16} /> No high or critical alerts in this period.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="bg-slate-50 text-xs text-slate-500 text-left">
                  <tr><th className="px-4 py-2">Time</th><th className="px-4 py-2">Level</th><th className="px-4 py-2">Alert</th><th className="px-4 py-2">Source</th><th className="px-4 py-2">From IP</th><th className="px-4 py-2"></th></tr>
                </thead>
                <tbody>
                  {d.recent.map(a => (
                    <tr key={a.id} className="border-t border-surface-600 hover:bg-slate-50">
                      <td className="px-4 py-2 whitespace-nowrap text-slate-500" title={a.timestamp}>{fmtTime(a.timestamp)}</td>
                      <td className="px-4 py-2"><span className={`badge ${lvlBadge(a.level)}`}>L{a.level}</span></td>
                      <td className="px-4 py-2 text-slate-800">{a.description}{a.tactics.length > 0 && <span className="text-xs text-slate-400"> · {a.tactics.join(', ')}</span>}</td>
                      <td className="px-4 py-2 whitespace-nowrap">{a.source}</td>
                      <td className="px-4 py-2 font-mono whitespace-nowrap">{a.srcip || '—'}</td>
                      <td className="px-4 py-2"><button onClick={() => setView(a)} className="btn-ghost text-xs text-brand-600 whitespace-nowrap"><Eye size={14} /> View</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </>)}
      {list && <AlertList filter={list} range={range} onClose={() => setList(null)} onView={setView} />}
      {view && <AlertDetail alertRef={view} onClose={() => setView(null)} />}
    </div>
  )
}

const OS_OPTIONS = [
  { value: 'windows', label: 'Windows (server / laptop / desktop)' },
  { value: 'deb-amd64', label: 'Linux – Ubuntu / Debian (amd64)' },
  { value: 'rpm-x86_64', label: 'Linux – RHEL / Oracle / CentOS / Rocky (x86_64)' },
  { value: 'deb-arm64', label: 'Linux – Ubuntu / Debian (arm64)' },
  { value: 'rpm-aarch64', label: 'Linux – RHEL family (aarch64)' },
]
const SUGGESTED_GROUPS = ['windows-servers', 'linux-servers', 'windows-endpoints']

const STATUS_BADGE = {
  active: 'badge-green', disconnected: 'badge-red', never_connected: 'badge-yellow', pending: 'badge-blue',
}

function errMsg(e) { return e?.response?.data?.detail || e?.message || 'Request failed' }

function fmtTime(s) {
  if (!s) return '—'
  const d = new Date(s)
  if (isNaN(d)) return s
  const mins = Math.round((Date.now() - d.getTime()) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins} min ago`
  if (mins < 1440) return `${Math.round(mins / 60)} h ago`
  return d.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

function copy(text) {
  const ok = () => toast.success('Copied')
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text).then(ok).catch(() => toast.error('Copy failed'))
  const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select()
  try { document.execCommand('copy'); ok() } catch { toast.error('Copy failed') }
  document.body.removeChild(ta)
}

function download(name, text) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/plain' }))
  const a = document.createElement('a'); a.href = url; a.download = name; a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function CodeBox({ text, filename }) {
  return (
    <div className="rounded-xl border border-surface-600 overflow-hidden">
      <div className="flex items-center justify-between gap-2 px-3 py-2 bg-surface-700 border-b border-surface-600">
        <span className="flex items-center gap-1.5 text-xs font-medium text-slate-600 min-w-0 truncate"><Terminal size={13} /> {filename || 'commands'}</span>
        <div className="flex gap-1.5 shrink-0">
          <button onClick={() => copy(text)} className="btn-ghost text-xs py-1 px-2"><Copy size={13} /> Copy</button>
          {filename && <button onClick={() => download(filename, text)} className="btn-ghost text-xs py-1 px-2"><Download size={13} /> Download</button>}
        </div>
      </div>
      <pre className="p-3 text-[12px] leading-relaxed font-mono bg-slate-900 text-slate-100 overflow-x-auto max-h-96 whitespace-pre">{text}</pre>
    </div>
  )
}

// ── Servers / laptops ───────────────────────────────────────────────────────
function AgentsTab({ status, reloadStatus }) {
  const [agents, setAgents] = useState([])
  const [groups, setGroups] = useState([])
  const [loading, setLoading] = useState(true)
  const [form, setForm] = useState({ name: '', os: 'windows', group: 'windows-servers' })
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState(null)

  const load = () => {
    setLoading(true)
    Promise.all([wazuhApi.agents(), wazuhApi.groups()])
      .then(([a, g]) => { setAgents(a.data); setGroups(g.data) })
      .catch(e => toast.error(errMsg(e)))
      .finally(() => setLoading(false))
  }
  useEffect(load, [])

  const groupNames = Array.from(new Set([...SUGGESTED_GROUPS, ...groups.map(g => g.name)]))

  const submit = async (e) => {
    e.preventDefault()
    setBusy(true); setResult(null)
    try {
      const r = await wazuhApi.script(form)
      setResult(r.data)
      if (r.data.group_created) toast.success(`Group "${r.data.group}" created in Wazuh`)
      load()
    } catch (err) { toast.error(errMsg(err)) } finally { setBusy(false) }
  }

  const remove = async (a) => {
    if (!window.confirm(`Remove agent "${a.name}" (ID ${a.id}) from Wazuh?\n\nIts key is deleted; the machine stops reporting until re-enrolled. Stored alerts are kept.`)) return
    try { await wazuhApi.deleteAgent(a.id); toast.success('Agent removed'); load(); reloadStatus() } catch (e) { toast.error(errMsg(e)) }
  }

  return (
    <div className="space-y-6">
      <div className="card p-5 space-y-4">
        <div>
          <h2 className="text-base font-semibold text-slate-800">Add a server / laptop</h2>
          <p className="text-sm text-slate-500">Fill in the details, generate the script, and run it on that machine. It installs the Wazuh agent and registers itself automatically.</p>
        </div>
        <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <label className="space-y-1">
            <span className="text-xs font-medium text-slate-600">Device name (as it will appear in Wazuh)</span>
            <input className="input" required maxLength={64} placeholder="e.g. HO-DC01 or rajeev-laptop" value={form.name}
                   onChange={e => setForm(f => ({ ...f, name: e.target.value.replace(/\s+/g, '-') }))} />
          </label>
          <label className="space-y-1">
            <span className="text-xs font-medium text-slate-600">Operating system</span>
            <select className="input" value={form.os} onChange={e => {
              const os = e.target.value
              setForm(f => ({ ...f, os, group: os === 'windows' ? 'windows-servers' : 'linux-servers' }))
            }}>
              {OS_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </label>
          <label className="space-y-1">
            <span className="text-xs font-medium text-slate-600">Group</span>
            <input className="input" list="wz-groups" required maxLength={64} value={form.group}
                   onChange={e => setForm(f => ({ ...f, group: e.target.value.replace(/\s+/g, '-') }))} />
            <datalist id="wz-groups">{groupNames.map(g => <option key={g} value={g} />)}</datalist>
          </label>
          <div className="md:col-span-3 flex flex-wrap items-center gap-3">
            <button className="btn-primary" disabled={busy}>
              {busy ? <Loader2 size={16} className="animate-spin" /> : <Terminal size={16} />} Generate install script
            </button>
            <span className="text-xs text-slate-500">The device needs TCP 1514 + 1515 open to {status?.manager_address}.</span>
          </div>
        </form>

        {result && (
          <div className="space-y-3 animate-fade-in">
            <div className="flex items-start gap-2 p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-sm text-emerald-800">
              <CheckCircle2 size={18} className="shrink-0 mt-0.5" />
              <div>
                Script ready for <b>{result.name}</b> ({result.package}, group <b>{result.group}</b>).
                Copy it to that machine and run: <code className="font-mono text-xs bg-white/70 px-1.5 py-0.5 rounded">{result.run}</code>
              </div>
            </div>
            <div className="flex items-start gap-2 p-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-800">
              <AlertTriangle size={16} className="shrink-0" />
              This script contains the Wazuh enrollment password. Share it only with the person installing it, and delete the file afterwards.
            </div>
            <CodeBox text={result.script} filename={result.filename} />
          </div>
        )}
      </div>

      <div className="card overflow-hidden">
        <div className="flex items-center justify-between px-5 py-3 border-b border-surface-600">
          <h2 className="text-sm font-semibold text-slate-800">Enrolled agents ({agents.length})</h2>
          <button onClick={() => { load(); reloadStatus() }} className="btn-ghost text-xs py-1.5 px-2.5"><RefreshCw size={13} /> Refresh</button>
        </div>
        {loading ? (
          <div className="py-10 flex justify-center"><Loader2 className="animate-spin text-slate-400" /></div>
        ) : agents.length === 0 ? (
          <p className="py-10 text-center text-sm text-slate-500">No agents yet. Generate a script above and run it on a machine.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-surface-700 text-xs text-slate-500 uppercase">
                <tr>{['ID', 'Name', 'IP', 'OS', 'Group', 'Status', 'Last seen', 'Version', ''].map(h => <th key={h} className="px-4 py-2.5 text-left font-semibold whitespace-nowrap">{h}</th>)}</tr>
              </thead>
              <tbody className="divide-y divide-surface-700">
                {agents.map(a => (
                  <tr key={a.id} className="hover:bg-surface-700/50">
                    <td className="px-4 py-2.5 font-mono text-xs">{a.id}</td>
                    <td className="px-4 py-2.5 font-medium text-slate-800 whitespace-nowrap">{a.name}</td>
                    <td className="px-4 py-2.5 font-mono text-xs">{a.ip || '—'}</td>
                    <td className="px-4 py-2.5 whitespace-nowrap">{a.os || '—'}</td>
                    <td className="px-4 py-2.5 whitespace-nowrap">{a.groups.join(', ') || '—'}</td>
                    <td className="px-4 py-2.5"><span className={STATUS_BADGE[a.status] || 'badge-gray'}>{a.status?.replace('_', ' ')}</span></td>
                    <td className="px-4 py-2.5 whitespace-nowrap">{fmtTime(a.last_seen)}</td>
                    <td className="px-4 py-2.5 text-xs">{a.version || '—'}</td>
                    <td className="px-4 py-2.5 text-right">
                      <button onClick={() => remove(a)} className="p-1.5 rounded-lg text-slate-400 hover:text-red-600 hover:bg-red-50" title="Remove from Wazuh"><Trash2 size={15} /></button>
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

// ── Network devices ─────────────────────────────────────────────────────────
function ConfigPanel({ cfg, deviceName, onClose }) {
  return (
    <div className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-3" onMouseDown={onClose}>
      <div className="card w-full max-w-2xl max-h-[90vh] overflow-y-auto p-5 space-y-4 animate-fade-in" onMouseDown={e => e.stopPropagation()}>
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="text-base font-semibold text-slate-800">Configure {deviceName}</h3>
            <p className="text-sm text-slate-500">{cfg.vendor} → send syslog to <b>{cfg.server}</b> ({cfg.port})</p>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-surface-700"><X size={18} /></button>
        </div>
        <ol className="list-decimal pl-5 space-y-1.5 text-sm text-slate-700">
          {cfg.steps.map((s, i) => <li key={i}>{s}</li>)}
        </ol>
        {cfg.cli && <CodeBox text={cfg.cli} />}
        <div className="flex items-start gap-2 p-3 rounded-xl bg-blue-50 border border-blue-200 text-xs text-blue-800"><Info size={15} className="shrink-0" /> {cfg.test}</div>
        <div className="flex items-start gap-2 p-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-800"><AlertTriangle size={15} className="shrink-0" /> {cfg.note}</div>
      </div>
    </div>
  )
}

function NetworkTab() {
  const [data, setData] = useState({ devices: [], vendors: {}, kinds: [] })
  const [loading, setLoading] = useState(true)
  const [form, setForm] = useState({ name: '', ip: '', kind: 'Firewall', vendor: 'sophos_xgs', site: '' })
  const [busy, setBusy] = useState(false)
  const [panel, setPanel] = useState(null)

  const load = () => {
    setLoading(true)
    wazuhApi.devices().then(r => setData(r.data)).catch(e => toast.error(errMsg(e))).finally(() => setLoading(false))
  }
  useEffect(load, [])

  const submit = async (e) => {
    e.preventDefault(); setBusy(true)
    try {
      const r = await wazuhApi.addDevice(form)
      toast.success('Device added')
      setPanel({ cfg: r.data.config, name: r.data.device.name })
      setForm(f => ({ ...f, name: '', ip: '', site: '' }))
      load()
    } catch (err) { toast.error(errMsg(err)) } finally { setBusy(false) }
  }

  const showConfig = async (d) => {
    try { const r = await wazuhApi.deviceConfig(d.id); setPanel({ cfg: r.data.config, name: d.name }) } catch (e) { toast.error(errMsg(e)) }
  }
  const remove = async (d) => {
    if (!window.confirm(`Remove "${d.name}" (${d.ip}) from this list?\n\nThis does not change the device; remove the syslog server on the device too.`)) return
    try { await wazuhApi.deleteDevice(d.id); toast.success('Removed'); load() } catch (e) { toast.error(errMsg(e)) }
  }

  return (
    <div className="space-y-6">
      <div className="card p-5 space-y-4">
        <div>
          <h2 className="text-base font-semibold text-slate-800">Add a firewall / switch / AP</h2>
          <p className="text-sm text-slate-500">No agent is installed on network devices: they send their logs (syslog) to Wazuh. Add the device here and the portal shows the exact settings to apply on it.</p>
        </div>
        <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-5 gap-3">
          <label className="space-y-1 md:col-span-1">
            <span className="text-xs font-medium text-slate-600">Name</span>
            <input className="input" required maxLength={100} placeholder="HO-Firewall-1" value={form.name} onChange={e => setForm(f => ({ ...f, name: e.target.value }))} />
          </label>
          <label className="space-y-1">
            <span className="text-xs font-medium text-slate-600">IP address</span>
            <input className="input font-mono" required placeholder="172.16.21.1" value={form.ip} onChange={e => setForm(f => ({ ...f, ip: e.target.value.trim() }))} />
          </label>
          <label className="space-y-1">
            <span className="text-xs font-medium text-slate-600">Type</span>
            <select className="input" value={form.kind} onChange={e => setForm(f => ({ ...f, kind: e.target.value }))}>
              {(data.kinds.length ? data.kinds : ['Firewall', 'Switch', 'Access Point', 'Router', 'Other']).map(k => <option key={k}>{k}</option>)}
            </select>
          </label>
          <label className="space-y-1">
            <span className="text-xs font-medium text-slate-600">Make / model</span>
            <select className="input" value={form.vendor} onChange={e => setForm(f => ({ ...f, vendor: e.target.value }))}>
              {Object.entries(data.vendors).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label className="space-y-1">
            <span className="text-xs font-medium text-slate-600">Site (optional)</span>
            <input className="input" maxLength={100} placeholder="HO" value={form.site} onChange={e => setForm(f => ({ ...f, site: e.target.value }))} />
          </label>
          <div className="md:col-span-5">
            <button className="btn-primary" disabled={busy}>{busy ? <Loader2 size={16} className="animate-spin" /> : <Plus size={16} />} Add device &amp; show config</button>
          </div>
        </form>
      </div>

      <div className="card overflow-hidden">
        <div className="flex items-center justify-between px-5 py-3 border-b border-surface-600">
          <h2 className="text-sm font-semibold text-slate-800">Network devices ({data.devices.length})</h2>
          <button onClick={load} className="btn-ghost text-xs py-1.5 px-2.5"><RefreshCw size={13} /> Refresh</button>
        </div>
        {loading ? (
          <div className="py-10 flex justify-center"><Loader2 className="animate-spin text-slate-400" /></div>
        ) : data.devices.length === 0 ? (
          <p className="py-10 text-center text-sm text-slate-500">No network devices yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-surface-700 text-xs text-slate-500 uppercase">
                <tr>{['Name', 'IP', 'Type', 'Make / model', 'Site', 'Logs in Wazuh', 'Alerts 24h', ''].map(h => <th key={h} className="px-4 py-2.5 text-left font-semibold whitespace-nowrap">{h}</th>)}</tr>
              </thead>
              <tbody className="divide-y divide-surface-700">
                {data.devices.map(d => (
                  <tr key={d.id} className="hover:bg-surface-700/50">
                    <td className="px-4 py-2.5 font-medium text-slate-800 whitespace-nowrap">{d.name}</td>
                    <td className="px-4 py-2.5 font-mono text-xs">{d.ip}</td>
                    <td className="px-4 py-2.5">{d.kind}</td>
                    <td className="px-4 py-2.5 whitespace-nowrap">{d.vendor_label}</td>
                    <td className="px-4 py-2.5">{d.site || '—'}</td>
                    <td className="px-4 py-2.5 whitespace-nowrap">
                      {d.last_log ? <span className="badge-green">Last: {fmtTime(d.last_log)}</span> : <span className="badge-yellow">Nothing received yet</span>}
                    </td>
                    <td className="px-4 py-2.5">{d.alerts_24h}</td>
                    <td className="px-4 py-2.5 text-right whitespace-nowrap">
                      <button onClick={() => showConfig(d)} className="btn-ghost text-xs py-1 px-2"><Terminal size={13} /> Config</button>
                      <button onClick={() => remove(d)} className="p-1.5 rounded-lg text-slate-400 hover:text-red-600 hover:bg-red-50" title="Remove"><Trash2 size={15} /></button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="px-5 py-3 text-xs text-slate-500 border-t border-surface-600">"Logs in Wazuh" shows the last security event Wazuh recorded from that IP (last 7 days). Routine logs that match no rule are not stored, so do the wrong-password test after configuring a device.</p>
      </div>

      {panel && <ConfigPanel cfg={panel.cfg} deviceName={panel.name} onClose={() => setPanel(null)} />}
    </div>
  )
}

// ── Policies (per group agent.conf) ─────────────────────────────────────────
const OS_BADGE = { Windows: 'badge-blue', Linux: 'badge-yellow', Both: 'badge-gray' }

function PoliciesTab() {
  const [data, setData] = useState(null)
  const [group, setGroup] = useState('')
  const [sel, setSel] = useState(new Set())
  const [newGroup, setNewGroup] = useState('')
  const [saving, setSaving] = useState(false)
  const [xml, setXml] = useState('')

  const load = (keep) => wazuhApi.policies().then(r => {
    setData(r.data)
    const g = keep || group || r.data.groups.find(x => x.name !== 'default')?.name || r.data.groups[0]?.name || ''
    setGroup(g)
    setSel(new Set(r.data.groups.find(x => x.name === g)?.selected || []))
  }).catch(e => toast.error(errMsg(e)))
  useEffect(() => { load() }, [])

  if (!data) return <div className="py-10 flex justify-center"><Loader2 className="animate-spin text-slate-400" /></div>

  const g = data.groups.find(x => x.name === group)
  const saved = new Set(g?.selected || [])
  const dirty = saved.size !== sel.size || [...sel].some(i => !saved.has(i))
  const pick = (name) => { setGroup(name); setSel(new Set(data.groups.find(x => x.name === name)?.selected || [])); setXml('') }
  const toggle = (id) => setSel(s => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n })
  const categories = [...new Set(data.policies.map(p => p.category))]

  const addGroup = () => {
    const n = newGroup.trim().replace(/\s+/g, '-')
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(n)) return toast.error('Group: letters, numbers, dot, dash, underscore')
    if (!data.groups.some(x => x.name === n)) setData(d => ({ ...d, groups: [...d.groups, { name: n, agents: 0, selected: [], managed: false }] }))
    setGroup(n); setSel(new Set()); setNewGroup(''); setXml('')
  }
  const preview = () => wazuhApi.policyPreview(group, [...sel]).then(r => setXml(r.data.xml)).catch(e => toast.error(errMsg(e)))
  const save = async () => {
    if (g?.managed === false && g?.agents > 0 &&
        !window.confirm(`Group "${group}" already has agents. Saving replaces this group's shared agent.conf with the portal policies. Continue?`)) return
    setSaving(true)
    try { const r = await wazuhApi.policySave(group, [...sel]); toast.success(r.data.message); setXml(''); await load(group) }
    catch (e) { toast.error(errMsg(e)) } finally { setSaving(false) }
  }

  return (
    <div className="space-y-6">
      <div className="card p-5 space-y-4">
        <div>
          <h2 className="text-base font-semibold text-slate-800">Security policies by group</h2>
          <p className="text-sm text-slate-500">Pick a group, tick what to monitor, and Save. Wazuh checks the configuration first and then pushes it to every agent in that group (within a few minutes).</p>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1">
            <span className="text-xs font-medium text-slate-600">Group</span>
            <select className="input min-w-[220px]" value={group} onChange={e => pick(e.target.value)}>
              {data.groups.map(x => <option key={x.name} value={x.name}>{x.name} ({x.agents} agent{x.agents === 1 ? '' : 's'})</option>)}
            </select>
          </label>
          <div className="flex gap-2 items-end">
            <label className="space-y-1">
              <span className="text-xs font-medium text-slate-600">or new group</span>
              <input className="input" placeholder="linux-servers" value={newGroup} onChange={e => setNewGroup(e.target.value)} maxLength={64} />
            </label>
            <button type="button" onClick={addGroup} className="btn-ghost"><Plus size={15} /> Add</button>
          </div>
          <div className="text-xs text-slate-500 pb-2">
            {g?.managed ? <>Last saved by {g.updated_by} · {g.updated_at}</> : 'Not managed by the portal yet'}
          </div>
        </div>
      </div>

      <div className="card p-5 space-y-3">
        <h3 className="text-sm font-semibold text-slate-800 flex items-center gap-2"><CheckCircle2 size={16} className="text-emerald-500" /> Always on (Wazuh agent defaults)</h3>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
          {data.defaults.map(d => (
            <div key={d.title} className="flex gap-3 p-3 rounded-xl bg-surface-700/60 border border-surface-600">
              <input type="checkbox" checked readOnly disabled className="mt-1 accent-emerald-600" />
              <div className="min-w-0">
                <p className="text-sm font-medium text-slate-700">{d.title} <span className={`${OS_BADGE[d.os]} ml-1`}>{d.os}</span></p>
                <p className="text-xs text-slate-500">{d.desc}</p>
              </div>
            </div>
          ))}
        </div>
      </div>

      {categories.map(cat => (
        <div key={cat} className="card p-5 space-y-3">
          <h3 className="text-sm font-semibold text-slate-800">{cat}</h3>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            {data.policies.filter(p => p.category === cat).map(p => {
              const on = sel.has(p.id)
              return (
                <label key={p.id} className={`flex gap-3 p-3 rounded-xl border cursor-pointer transition-colors ${on ? 'border-brand-400 bg-brand-500/5' : 'border-surface-600 hover:bg-surface-700/50'}`}>
                  <input type="checkbox" checked={on} onChange={() => toggle(p.id)} className="mt-1 w-4 h-4 accent-indigo-600" />
                  <div className="min-w-0 space-y-1">
                    <p className="text-sm font-medium text-slate-800">{p.title} <span className={`${OS_BADGE[p.os]} ml-1`}>{p.os}</span></p>
                    <p className="text-xs text-slate-500">{p.desc}</p>
                    {p.requires && <p className="text-xs text-amber-700 flex gap-1"><AlertTriangle size={12} className="shrink-0 mt-0.5" /> <span className="break-words">Needs: {p.requires}</span></p>}
                    <p className="text-[11px] text-slate-400">Alert volume: {p.noise}</p>
                  </div>
                </label>
              )
            })}
          </div>
        </div>
      ))}

      <div className="card p-4 flex flex-wrap items-center gap-3 sticky bottom-0 z-10">
        <button onClick={save} disabled={saving || !group} className="btn-primary">
          {saving ? <Loader2 size={16} className="animate-spin" /> : <ShieldCheck size={16} />} Save policy for “{group}”
        </button>
        <button onClick={preview} className="btn-ghost"><Terminal size={15} /> Preview config</button>
        <span className="text-xs text-slate-500">{sel.size} extra polic{sel.size === 1 ? 'y' : 'ies'} selected{dirty ? ' · unsaved changes' : ''}</span>
      </div>
      {xml && <CodeBox text={xml} filename={`agent.conf (${group})`} />}
    </div>
  )
}

export default function Wazuh() {
  const [tab, setTab] = useState('security')
  const [status, setStatus] = useState(null)
  const [err, setErr] = useState('')

  const [devs, setDevs] = useState([])
  const reloadStatus = () => {
    wazuhApi.devices().then(r => setDevs(r.data.devices || [])).catch(() => {})
    return wazuhApi.status().then(r => { setStatus(r.data); setErr('') }).catch(e => setErr(errMsg(e)))
  }
  useEffect(() => { reloadStatus() }, [tab])

  const a = status?.agents || {}
  const devLive = devs.filter(d => d.alerts_24h > 0).length
  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl md:text-2xl font-bold text-slate-900"><ShieldCheck className="text-brand-500" /> Wazuh SIEM</h1>
          <p className="text-sm text-slate-500">Onboard servers, laptops and network devices into Wazuh security monitoring.</p>
        </div>
        {status?.dashboard_url && (
          <a href={status.dashboard_url} target="_blank" rel="noopener noreferrer" className="btn-ghost text-sm"><ExternalLink size={15} /> Open Wazuh dashboard</a>
        )}
      </div>

      {err && <div className="card p-4 text-sm text-red-700 bg-red-50 border-red-200">Wazuh is not reachable: {err}</div>}
      {status && !status.configured && <div className="card p-4 text-sm text-amber-800 bg-amber-50 border-amber-200">Wazuh integration is not configured on the portal API.</div>}

      {status?.configured && (
        <div className="space-y-3">
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
            {[['Agents', a.total, 'text-slate-800'], ['Active', a.active, 'text-emerald-600'], ['Disconnected', a.disconnected, 'text-red-600'],
              ['Never connected', a.never_connected, 'text-amber-600'], ['Manager', `v${status.manager_version}`, 'text-slate-800']].map(([l, v, c]) => (
              <div key={l} className="card p-4"><p className="text-xs text-slate-500">{l}</p><p className={`text-xl font-bold ${c}`}>{v ?? 0}</p></div>
            ))}
          </div>
          <div className="grid grid-cols-3 gap-3">
            {[['Network devices', devs.length, 'text-slate-800'], ['Sending logs (24h)', devLive, 'text-emerald-600'],
              ['No logs (24h)', devs.length - devLive, devs.length - devLive ? 'text-red-600' : 'text-slate-800']].map(([l, v, c]) => (
              <button key={l} type="button" onClick={() => setTab('network')} className="card p-4 text-left hover:border-brand-300">
                <p className="text-xs text-slate-500 flex items-center gap-1"><Network size={13} /> {l}</p><p className={`text-xl font-bold ${c}`}>{v}</p>
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="flex gap-2 border-b border-surface-600">
        {[['security', Activity, 'Security Overview'], ['agents', Server, 'Servers / Laptops'], ['network', Network, 'Network Devices'], ['policies', ShieldCheck, 'Policies']].map(([k, Icon, l]) => (
          <button key={k} onClick={() => setTab(k)}
                  className={`flex items-center gap-2 px-4 py-2.5 text-sm font-medium border-b-2 -mb-px transition-colors ${tab === k ? 'border-brand-500 text-brand-600' : 'border-transparent text-slate-500 hover:text-slate-800'}`}>
            <Icon size={16} /> {l}
          </button>
        ))}
      </div>

      {status?.configured && tab === 'security' && <SecurityTab />}
      {status?.configured && tab === 'agents' && <AgentsTab status={status} reloadStatus={reloadStatus} />}
      {status?.configured && tab === 'network' && <NetworkTab />}
      {status?.configured && tab === 'policies' && <PoliciesTab />}
    </div>
  )
}
