import { useEffect, useMemo, useState } from 'react'
import toast from 'react-hot-toast'
import { Wrench, RefreshCw, Play, FileCode2, ListChecks, Monitor, Download, Plus, X, Eye, ShieldCheck, Check, Ban, UserCheck, CalendarClock } from 'lucide-react'
import { patchApi, authApi } from '../api/client'
import QRCode from 'qrcode'

const TABS = [
  { id: 'devices', label: 'Devices', icon: Monitor },
  { id: 'library', label: 'Script Library', icon: FileCode2 },
  { id: 'run', label: 'Run / Push', icon: Play },
  { id: 'results', label: 'Results', icon: ListChecks },
]
const RISK = { low: 'bg-green-100 text-green-700', medium: 'bg-amber-100 text-amber-700', high: 'bg-red-100 text-red-700' }
const STATUS = {
  success: 'bg-green-100 text-green-700', failed: 'bg-red-100 text-red-700', denied: 'bg-red-100 text-red-700',
  timeout: 'bg-amber-100 text-amber-700', interrupted: 'bg-amber-100 text-amber-700', offline: 'bg-ink-100 text-ink-600',
  running: 'bg-blue-100 text-blue-700', queued: 'bg-blue-50 text-blue-600',
  cancelled: 'bg-ink-100 text-ink-500', unknown: 'bg-amber-100 text-amber-700',
}
const Pill = ({ cls, children }) => <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${cls}`}>{children}</span>
const APPROVAL = { approved: 'bg-green-100 text-green-700', pending: 'bg-amber-100 text-amber-700', rejected: 'bg-red-100 text-red-700' }

function MfaGate({ onDone }) {
  const [st, setSt] = useState(null)
  const [setup, setSetup] = useState(null)
  const [code, setCode] = useState('')
  const [qr, setQr] = useState(null)
  const [showKey, setShowKey] = useState(false)
  // QR is drawn in the browser from the otpauth:// URI; the secret never leaves this page
  useEffect(() => {
    if (!setup?.otpauth_uri) return
    QRCode.toDataURL(setup.otpauth_uri, { width: 220, margin: 1 }).then(setQr).catch(() => setShowKey(true))
  }, [setup])
  useEffect(() => { authApi.mfaStatus().then((r) => setSt(r.data)).catch(() => setSt({ enrolled: false })) }, [])
  const start = async () => { try { setSetup((await authApi.mfaSetup()).data) } catch (e) { toast.error(e?.response?.data?.detail || 'Setup failed') } }
  const enable = async () => {
    try { await authApi.mfaEnable(code); toast.success('MFA enabled. Please log in again with your code.'); localStorage.removeItem('token'); localStorage.removeItem('user'); window.location.href = '/portal/login' }
    catch (e) { toast.error(e?.response?.data?.detail || 'Wrong code') }
  }
  const relogin = () => { localStorage.removeItem('token'); localStorage.removeItem('user'); window.location.href = '/portal/login' }
  return (
    <div className="card p-6 max-w-xl space-y-4">
      <h2 className="text-lg font-semibold flex items-center gap-2"><ShieldCheck size={20} className="text-brand-500" /> MFA required for Patch &amp; Scripts</h2>
      {!st ? <p className="text-sm text-ink-500">Checking…</p> : st.enrolled ? (
        <>
          <p className="text-sm text-ink-600">Your account has MFA, but this session was opened without a code. Log in again and enter the code from your authenticator app.</p>
          <button className="btn-primary" onClick={relogin}>Log out and log in with code</button>
        </>
      ) : !setup ? (
        <>
          <p className="text-sm text-ink-600">Patch &amp; Scripts runs code as SYSTEM on managed devices, so it needs an authenticator app (Microsoft / Google Authenticator) on your phone.</p>
          <button className="btn-primary" onClick={start}>Set up MFA</button>
        </>
      ) : (
        <>
          <ol className="text-sm text-ink-600 list-decimal pl-5 space-y-1">
            <li>Open Microsoft / Google Authenticator and choose <b>Add account → Scan a QR code</b>.</li>
            <li>Scan the code below, then type the 6-digit code it shows.</li>
          </ol>
          {qr && <img src={qr} alt="MFA QR code" width={220} height={220} className="rounded-xl border border-ink-100" />}
          {!showKey ? (
            <button type="button" className="text-xs text-brand-600 hover:underline" onClick={() => setShowKey(true)}>Can't scan? Enter the key manually</button>
          ) : (
            <>
              <p className="text-xs text-ink-600">Choose <b>Enter a setup key</b>, account name <b>Sysnet Portal</b>, time-based:</p>
              <div className="font-mono text-sm bg-ink-50 rounded-xl p-3 break-all select-all">{setup.secret.replace(/(.{4})/g, '$1 ').trim()}</div>
            </>
          )}
          <p className="text-xs text-ink-500">Shown only once. Do not screenshot or share the QR code or key.</p>
          <div className="flex gap-2 items-center">
            <input className="input w-40 tracking-widest text-center" maxLength={6} inputMode="numeric" placeholder="123456" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} />
            <button className="btn-primary" onClick={enable} disabled={code.length !== 6}>Verify &amp; enable</button>
          </div>
        </>
      )}
    </div>
  )
}

const fmt = (s) => (s ? new Date(s).toLocaleString() : '—')
const errMsg = (e, d) => e?.response?.data?.detail || d

function PatchStatus({ st, onScan, scanning }) {
  if (!st) return null
  const tile = (label, value, cls, sub) => (
    <div className="card p-4">
      <div className="text-xs text-ink-500">{label}</div>
      <div className={`text-2xl font-bold ${cls}`}>{value}</div>
      {sub && <div className="text-xs text-ink-400 mt-0.5">{sub}</div>}
    </div>
  )
  const a = st.autoscan || {}
  const when = (x) => (x ? new Date(x).toLocaleString() : '—')
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        {tile('Devices', st.total, 'text-ink-900', `${st.online} online`)}
        {tile('Up to date', st.up_to_date, 'text-green-600')}
        {tile('Need updates', st.needs_updates, st.needs_updates ? 'text-amber-600' : 'text-ink-900', `${st.missing_total} updates missing`)}
        {tile('Reboot pending', st.reboot_pending, st.reboot_pending ? 'text-amber-600' : 'text-ink-900')}
        {tile('Not scanned / old', `${st.not_scanned} / ${st.stale}`, st.not_scanned + st.stale ? 'text-ink-600' : 'text-ink-900', 'old = last scan over 3 days')}
      </div>
      <div className="card p-3 flex flex-wrap items-center justify-between gap-3 text-sm">
        <div className="flex items-center gap-2 text-ink-600">
          <CalendarClock size={16} className="text-brand-500" />
          {a.enabled
            ? <span>Auto-scan <b>{a.days}</b> at <b>{a.time}</b> (read-only, nothing is installed) · last: {when(a.last_run?.at)} · next: {when(a.next_run)}</span>
            : <span>Auto-scan is off (PATCH_AUTOSCAN=off)</span>}
          {a.last_error && <span className="text-red-600">· last attempt failed: {a.last_error}</span>}
          {st.error && <span className="text-red-600">· {st.error}</span>}
        </div>
        <button onClick={onScan} disabled={scanning} className="btn-ghost flex items-center gap-2">
          <RefreshCw size={14} className={scanning ? 'animate-spin' : ''} /> Scan all now
        </button>
      </div>
      {st.attention?.length > 0 && (
        <div className="card overflow-x-auto">
          <div className="px-4 pt-3 text-sm font-semibold text-ink-800">Needs attention</div>
          <table className="w-full text-sm">
            <thead><tr className="text-left text-ink-500 border-b border-ink-100">
              <th className="py-2 px-4">Device</th><th className="py-2 px-4">OS</th><th className="py-2 px-4">Missing updates</th>
              <th className="py-2 px-4">Reboot</th><th className="py-2 px-4">Checked</th></tr></thead>
            <tbody>{st.attention.map((d) => (
              <tr key={d.name} className="border-b border-ink-50">
                <td className="py-2 px-4 font-medium">{d.name}{!d.online && <span className="text-xs text-ink-400"> (offline)</span>}</td>
                <td className="py-2 px-4">{d.platform}</td>
                <td className="py-2 px-4">{d.missing ? <Pill cls="bg-amber-100 text-amber-700">{d.missing}</Pill> : '0'}</td>
                <td className="py-2 px-4">{d.reboot ? <Pill cls="bg-amber-100 text-amber-700">yes</Pill> : 'no'}</td>
                <td className="py-2 px-4 text-xs text-ink-500">{when(d.checked_at)}</td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
    </div>
  )
}

export default function PatchScripts() {
  const [tab, setTab] = useState('devices')
  const [devices, setDevices] = useState([])
  const [scripts, setScripts] = useState([])
  const [runs, setRuns] = useState([])
  const [loading, setLoading] = useState(false)
  const [runDetail, setRunDetail] = useState(null)
  const [viewScript, setViewScript] = useState(null)
  const [editing, setEditing] = useState(null)
  // run form
  const [scriptId, setScriptId] = useState('')
  const [picked, setPicked] = useState([])
  const [confirm, setConfirm] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [needMfa, setNeedMfa] = useState(false)
  const [appr, setAppr] = useState({ me_is_approver: false, approvers: [], candidates: [] })
  const [pst, setPst] = useState(null)
  const [scanning, setScanning] = useState(false)

  const mfaCatch = (e, msg) => { if (e?.response?.data?.detail === 'MFA_REQUIRED_FOR_PATCH') setNeedMfa(true); else toast.error(errMsg(e, msg)) }
  const loadDevices = () => patchApi.devices().then((r) => setDevices(r.data)).catch((e) => mfaCatch(e, 'Could not load devices'))
  const loadScripts = () => patchApi.scripts().then((r) => setScripts(r.data)).catch((e) => mfaCatch(e, 'Could not load scripts'))
  const loadAppr = () => patchApi.approvers().then((r) => setAppr(r.data)).catch(() => {})
  const loadRuns = () => patchApi.runs().then((r) => setRuns(r.data)).catch(() => {})
  const loadStatus = () => patchApi.status().then((r) => setPst(r.data)).catch(() => {})
  const scanAll = async () => {
    if (!window.confirm('Run the read-only update scan on all devices now?')) return
    setScanning(true)
    try { const r = await patchApi.scanAll(); toast.success(`Scan started: run ${r.data.run_ids.join(', ') || 'none (no devices)'}`); loadRuns() }
    catch (e) { toast.error(errMsg(e, 'Could not start the scan')) } finally { setScanning(false) }
  }
  const loadAll = () => { setLoading(true); Promise.all([loadStatus(), loadDevices(), loadScripts(), loadRuns(), loadAppr()]).finally(() => setLoading(false)) }
  useEffect(loadAll, [])

  // poll the open run while anything is queued/running
  useEffect(() => {
    if (!runDetail) return
    const active = runDetail.results.some((x) => x.status === 'queued' || x.status === 'running')
    if (!active) return
    const t = setTimeout(() => openRun(runDetail.id, true), 5000)
    return () => clearTimeout(t)
  }, [runDetail])

  const openRun = (id, quiet) => patchApi.run(id).then((r) => { setRunDetail(r.data); if (!quiet) loadRuns() }).catch(() => toast.error('Could not load run'))

  const script = scripts.find((s) => String(s.id) === String(scriptId))
  const eligible = useMemo(() => devices.filter((d) => !script || d.platform === script.platform), [devices, script])
  const toggle = (id) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]))

  const startRun = async () => {
    if (!script) return toast.error('Choose a script')
    if (!picked.length) return toast.error('Choose at least one device')
    setBusy(true)
    try {
      const r = await patchApi.start({ script_id: script.id, node_ids: picked, confirm, note: note || null })
      toast.success(`Run #${r.data.run_id} started: ${r.data.queued} queued, ${r.data.offline} offline`)
      setPicked([]); setConfirm(''); setNote('')
      setTab('results'); openRun(r.data.run_id)
    } catch (e) {
      toast.error(errMsg(e, 'Could not start the run'))
    } finally { setBusy(false) }
  }

  const cancelRun = async (id) => {
    if (!window.confirm('Cancel devices that have not started yet? A script already running on a device keeps running until it finishes or hits its timeout.')) return
    try { const r = await patchApi.cancel(id); toast.success(`${r.data.cancelled} cancelled, ${r.data.still_running} already running`); openRun(id) }
    catch (e) { toast.error(errMsg(e, 'Cancel failed')) }
  }

  const csv = async (id) => {
    const r = await patchApi.csv(id)
    const url = URL.createObjectURL(new Blob([r.data], { type: 'text/csv' }))
    const a = document.createElement('a'); a.href = url; a.download = `patch-run-${id}.csv`; a.click(); URL.revokeObjectURL(url)
  }

  const review = async (s, decision) => {
    const comment = window.prompt(`${decision === 'approve' ? 'Approve' : 'Reject'} "${s.name}" v${s.version}. Review comment / CR reference:`)
    if (!comment || comment.trim().length < 3) return
    try { await patchApi.review(s.id, decision, comment.trim()); toast.success(`Script ${decision}d`); loadScripts() }
    catch (e) { toast.error(errMsg(e, 'Review failed')) }
  }
  const grant = async (uid) => { try { await patchApi.grantApprover(Number(uid)); toast.success('Approver added'); loadAppr() } catch (e) { toast.error(errMsg(e, 'Failed')) } }
  const revoke = async (uid) => { if (!window.confirm('Remove this approver?')) return; try { await patchApi.revokeApprover(uid); loadAppr() } catch (e) { toast.error(errMsg(e, 'Failed')) } }

  const saveScript = async () => {
    try {
      const body = { ...editing, timeout_s: Number(editing.timeout_s) }
      if (editing.id) await patchApi.editScript(editing.id, body); else await patchApi.addScript(body)
      toast.success('Saved as a new version: it needs approval before it can run'); setEditing(null); loadScripts()
    } catch (e) { toast.error(errMsg(e, 'Could not save script')) }
  }

  return (
    <div className="space-y-5">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-ink-900 flex items-center gap-2">
            <Wrench size={24} className="text-brand-500" /> Patch &amp; Scripts
          </h1>
          <p className="text-sm text-ink-500 mt-1">
            Push approved scripts to Sysnet Central agents. Scripts run as SYSTEM in the background (no user prompt) —
            follow change approval, try a test device first, and reboot only in a maintenance window. Every run is audited.
          </p>
        </div>
        <button onClick={loadAll} className="btn-ghost flex items-center gap-2 shrink-0">
          <RefreshCw size={16} className={loading ? 'animate-spin' : ''} /> Refresh
        </button>
      </div>

      {needMfa ? <MfaGate /> : <>
      <PatchStatus st={pst} onScan={scanAll} scanning={scanning} />
      <div className="flex gap-2 border-b border-ink-100">
        {TABS.map((t) => (
          <button key={t.id} onClick={() => setTab(t.id)}
            className={`flex items-center gap-2 px-4 py-2 text-sm font-medium border-b-2 -mb-px ${tab === t.id ? 'border-brand-500 text-brand-600' : 'border-transparent text-ink-500 hover:text-ink-800'}`}>
            <t.icon size={16} /> {t.label}
          </button>
        ))}
      </div>

      {tab === 'devices' && (
        <div className="card overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-ink-500 border-b border-ink-100">
              <th className="py-3 px-4">Device</th><th className="py-3 px-4">Group</th><th className="py-3 px-4">OS</th>
              <th className="py-3 px-4">Agent</th><th className="py-3 px-4">Missing updates</th><th className="py-3 px-4">Reboot pending</th><th className="py-3 px-4">Last checked</th>
            </tr></thead>
            <tbody>
              {!loading && devices.length === 0 && <tr><td colSpan={7} className="py-6 text-center text-ink-400">No devices visible to the automation account. Add it to a device group in Sysnet Central.</td></tr>}
              {devices.map((d) => (
                <tr key={d.id} className="border-b border-ink-50">
                  <td className="py-3 px-4 font-medium text-ink-900">{d.name}</td>
                  <td className="py-3 px-4 text-ink-600">{d.group}</td>
                  <td className="py-3 px-4 text-ink-600">{d.os || d.platform}</td>
                  <td className="py-3 px-4"><Pill cls={d.online ? 'bg-green-100 text-green-700' : 'bg-ink-100 text-ink-600'}>{d.online ? 'online' : 'offline'}</Pill></td>
                  <td className="py-3 px-4">{d.compliance?.missing_count == null ? <span className="text-ink-400">not scanned</span>
                    : <Pill cls={d.compliance.missing_count === 0 ? 'bg-green-100 text-green-700' : 'bg-amber-100 text-amber-700'}>{d.compliance.missing_count}</Pill>}</td>
                  <td className="py-3 px-4">{d.compliance?.reboot_required == null ? '—' : d.compliance.reboot_required ? <Pill cls="bg-amber-100 text-amber-700">yes</Pill> : 'no'}</td>
                  <td className="py-3 px-4 text-ink-500 text-xs">{fmt(d.compliance?.checked_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'library' && (
        <div className="space-y-3">
          <div className="card p-4 text-sm space-y-2">
            <div className="font-medium text-ink-800 flex items-center gap-2"><UserCheck size={16} /> Patch approvers {appr.me_is_approver && <Pill cls="bg-green-100 text-green-700">you are an approver</Pill>}</div>
            <p className="text-xs text-ink-500">A script version runs only after an approver who is <b>not its author</b> approves it. Any edit creates a new version that needs approval again. Built-in low-risk (scan/inventory) scripts are pre-approved.</p>
            <div className="flex flex-wrap gap-2">
              {appr.approvers.length === 0 && <span className="text-xs text-amber-700">No approvers yet: nothing except low-risk scans can run.</span>}
              {appr.approvers.map((a) => (
                <span key={a.user_id} className="px-2 py-1 rounded-lg bg-ink-50 text-xs flex items-center gap-1">{a.email}
                  <button title="Remove" onClick={() => revoke(a.user_id)}><X size={12} /></button></span>
              ))}
              {appr.candidates.length > 0 && (
                <select className="input text-xs w-auto" value="" onChange={(e) => e.target.value && grant(e.target.value)}>
                  <option value="">+ add approver (another admin)…</option>
                  {appr.candidates.map((c) => <option key={c.user_id} value={c.user_id}>{c.email}</option>)}
                </select>
              )}
            </div>
          </div>
          <div className="flex justify-end">
            <button className="btn-primary flex items-center gap-2" onClick={() => setEditing({ name: '', description: '', platform: 'windows', category: 'custom', risk: 'medium', body: '', timeout_s: 900, enabled: true })}>
              <Plus size={16} /> New script
            </button>
          </div>
          <div className="card overflow-x-auto">
            <table className="w-full text-sm">
              <thead><tr className="text-left text-ink-500 border-b border-ink-100">
                <th className="py-3 px-4">Script</th><th className="py-3 px-4">Platform</th><th className="py-3 px-4">Category</th>
                <th className="py-3 px-4">Risk</th><th className="py-3 px-4">Version</th><th className="py-3 px-4">Approval</th><th className="py-3 px-4 text-right">Actions</th>
              </tr></thead>
              <tbody>
                {scripts.map((s) => (
                  <tr key={s.id} className="border-b border-ink-50">
                    <td className="py-3 px-4"><div className="font-medium text-ink-900">{s.name}{!s.enabled && <span className="text-ink-400"> (disabled)</span>}</div><div className="text-xs text-ink-500">{s.description}</div></td>
                    <td className="py-3 px-4 text-ink-600">{s.platform}</td>
                    <td className="py-3 px-4 text-ink-600">{s.category}</td>
                    <td className="py-3 px-4"><Pill cls={RISK[s.risk]}>{s.risk}</Pill></td>
                    <td className="py-3 px-4 text-xs text-ink-500">v{s.version} · {s.builtin ? 'built-in' : s.updated_by}</td>
                    <td className="py-3 px-4 text-xs">
                      <Pill cls={APPROVAL[s.approval?.status] || 'bg-ink-100 text-ink-600'}>{s.approval?.status || 'pending'}</Pill>
                      {s.approval?.approved_by && <div className="text-ink-400 mt-1" title={s.approval.comment || ''}>{s.approval.approved_by}</div>}
                      {s.approval && !s.approval.hash_ok && <div className="text-red-600 mt-1">hash mismatch</div>}
                    </td>
                    <td className="py-3 px-4"><div className="flex justify-end gap-2">
                      <button className="btn-ghost text-xs flex items-center gap-1" onClick={() => setViewScript(s)}><Eye size={14} /> View</button>
                      {appr.me_is_approver && s.approval?.status !== 'approved' && (<>
                        <button className="btn-ghost text-xs flex items-center gap-1 text-green-700" onClick={() => review(s, 'approve')}><Check size={14} /> Approve</button>
                        <button className="btn-ghost text-xs flex items-center gap-1 text-red-600" onClick={() => review(s, 'reject')}><Ban size={14} /> Reject</button>
                      </>)}
                      {s.builtin ? <button className="btn-ghost text-xs" onClick={() => setEditing({ ...s, id: undefined, name: `${s.name} (copy)`, category: 'custom', enabled: true })}>Copy</button>
                        : <button className="btn-ghost text-xs" onClick={() => setEditing({ ...s, enabled: !!s.enabled })}>Edit</button>}
                    </div></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'run' && (
        <div className="card p-5 space-y-4">
          <div className="grid md:grid-cols-2 gap-4">
            <label className="text-sm">Script
              <select className="input mt-1 w-full" value={scriptId} onChange={(e) => { setScriptId(e.target.value); setPicked([]) }}>
                <option value="">— choose —</option>
                {scripts.filter((s) => s.enabled && s.approval?.status === 'approved').map((s) => <option key={s.id} value={s.id}>[{s.platform}] {s.name} ({s.risk} risk)</option>)}
              </select>
            </label>
            <label className="text-sm">Change / ticket reference {script && !['scan', 'inventory'].includes(script.category) ? <b className="text-red-600">(required)</b> : '(optional for scans)'}
              <input className="input mt-1 w-full" maxLength={300} value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. CR-2026-112 / GLPI #1234" />
            </label>
          </div>
          {script && <p className="text-sm text-ink-600">{script.description} <Pill cls={RISK[script.risk]}>{script.risk} risk</Pill></p>}
          <div>
            <div className="flex items-center justify-between mb-2">
              <span className="text-sm font-medium text-ink-700">Devices ({picked.length} selected, max 50)</span>
              <div className="flex gap-2">
                <button className="btn-ghost text-xs" onClick={() => setPicked(eligible.filter((d) => d.online).map((d) => d.id).slice(0, 50))}>Select all online</button>
                <button className="btn-ghost text-xs" onClick={() => setPicked([])}>Clear</button>
              </div>
            </div>
            <div className="border border-ink-100 rounded-xl max-h-72 overflow-y-auto divide-y divide-ink-50">
              {eligible.length === 0 && <p className="p-4 text-sm text-ink-400">No matching devices.</p>}
              {eligible.map((d) => (
                <label key={d.id} className="flex items-center gap-3 px-4 py-2 text-sm cursor-pointer hover:bg-ink-50/50">
                  <input type="checkbox" checked={picked.includes(d.id)} onChange={() => toggle(d.id)} />
                  <span className="font-medium text-ink-900">{d.name}</span>
                  <span className="text-ink-500 text-xs">{d.group}</span>
                  <Pill cls={d.online ? 'bg-green-100 text-green-700' : 'bg-ink-100 text-ink-600'}>{d.online ? 'online' : 'offline'}</Pill>
                </label>
              ))}
            </div>
          </div>
          {picked.length > 5 && (
            <label className="text-sm block">Type <b>RUN</b> to confirm pushing to {picked.length} devices
              <input className="input mt-1 w-40" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
            </label>
          )}
          <button disabled={busy} onClick={startRun} className="btn-primary flex items-center gap-2"><Play size={16} /> {busy ? 'Starting…' : 'Run now'}</button>
        </div>
      )}

      {tab === 'results' && (
        <div className="grid lg:grid-cols-5 gap-4">
          <div className="card lg:col-span-2 overflow-y-auto max-h-[70vh]">
            {runs.length === 0 && <p className="p-4 text-sm text-ink-400">No runs yet.</p>}
            {runs.map((r) => (
              <button key={r.id} onClick={() => openRun(r.id)}
                className={`w-full text-left px-4 py-3 border-b border-ink-50 hover:bg-ink-50/50 ${runDetail?.id === r.id ? 'bg-brand-50' : ''}`}>
                <div className="flex justify-between text-sm"><span className="font-medium text-ink-900">#{r.id} {r.script_name}</span><span className="text-xs text-ink-400">{fmt(r.created_at)}</span></div>
                <div className="text-xs text-ink-500 mt-1">{r.requested_by} · {r.device_count} device(s){r.note ? ` · ${r.note}` : ''}</div>
                <div className="flex gap-1 mt-1 flex-wrap">{Object.entries(r.counts).map(([k, v]) => <Pill key={k} cls={STATUS[k] || ''}>{k} {v}</Pill>)}</div>
              </button>
            ))}
          </div>
          <div className="card lg:col-span-3 p-4 overflow-y-auto max-h-[70vh]">
            {!runDetail ? <p className="text-sm text-ink-400">Select a run.</p> : (
              <div className="space-y-3">
                <div className="flex justify-between items-start">
                  <div>
                    <div className="font-semibold text-ink-900">Run #{runDetail.id}: {runDetail.script_name} (v{runDetail.script_version})</div>
                    <div className="text-xs text-ink-500">approved by {runDetail.approved_by || '—'} · run by {runDetail.requested_by} from {runDetail.ip_address} · {fmt(runDetail.created_at)} · sha256 {runDetail.script_sha256.slice(0, 12)}…</div>
                  </div>
                  <div className="flex gap-2">
                    {runDetail.results.some((x) => x.status === 'queued' || x.status === 'running') && (
                      <button onClick={() => cancelRun(runDetail.id)} className="btn-ghost text-xs flex items-center gap-1 text-red-600"><X size={14} /> Cancel</button>)}
                    <button onClick={() => csv(runDetail.id)} className="btn-ghost text-xs flex items-center gap-1"><Download size={14} /> CSV</button>
                  </div>
                </div>
                {runDetail.cancelled_by && <div className="text-xs text-ink-500">Cancelled by {runDetail.cancelled_by} · {fmt(runDetail.cancelled_at)}</div>}
                {runDetail.results.map((x) => (
                  <details key={x.id} className="border border-ink-100 rounded-xl">
                    <summary className="px-4 py-2 cursor-pointer flex items-center gap-3 text-sm">
                      <span className="font-medium text-ink-900">{x.node_name}</span>
                      <Pill cls={STATUS[x.status] || ''}>{x.status}</Pill>
                      {x.missing_count != null && <span className="text-xs text-ink-500">missing: {x.missing_count}</span>}
                      {x.reboot_required ? <span className="text-xs text-amber-600">reboot required</span> : null}
                      {x.exit_code != null && <span className={`text-xs ${x.exit_code === 0 ? 'text-ink-500' : 'text-red-600'}`}>exit {x.exit_code}</span>}
                      {x.duration_ms != null && <span className="text-xs text-ink-400">{(x.duration_ms / 1000).toFixed(1)}s</span>}
                      {x.run_as && <span className="text-xs text-ink-400">as {x.run_as}</span>}
                    </summary>
                    <pre className="px-4 pb-3 text-xs whitespace-pre-wrap text-ink-700 max-h-80 overflow-y-auto">{x.output || '(no output yet)'}</pre>
                  </details>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      </>}

      {viewScript && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4" onClick={() => setViewScript(null)}>
          <div className="bg-white rounded-2xl max-w-3xl w-full p-5 space-y-3" onClick={(e) => e.stopPropagation()}>
            <div className="flex justify-between"><h3 className="font-semibold">{viewScript.name} (v{viewScript.version})</h3><button onClick={() => setViewScript(null)}><X size={18} /></button></div>
            <pre className="text-xs bg-ink-50 rounded-xl p-3 whitespace-pre-wrap max-h-96 overflow-y-auto">{viewScript.body}</pre>
            <p className="text-xs text-ink-500">sha256 {viewScript.sha256}</p>
          </div>
        </div>
      )}

      {editing && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4">
          <div className="bg-white rounded-2xl max-w-3xl w-full p-5 space-y-3">
            <div className="flex justify-between"><h3 className="font-semibold">{editing.id ? 'Edit script' : 'New script'}</h3><button onClick={() => setEditing(null)}><X size={18} /></button></div>
            <input className="input w-full" placeholder="Name" value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
            <input className="input w-full" placeholder="Description" value={editing.description} onChange={(e) => setEditing({ ...editing, description: e.target.value })} />
            <div className="grid grid-cols-4 gap-2">
              <select className="input" value={editing.platform} onChange={(e) => setEditing({ ...editing, platform: e.target.value })}><option value="windows">windows</option><option value="linux">linux</option><option value="macos">macos (Mac)</option></select>
              <select className="input" value={editing.category} onChange={(e) => setEditing({ ...editing, category: e.target.value })}>{['scan', 'patch', 'apps', 'reboot', 'inventory', 'maintenance', 'custom'].map((c) => <option key={c}>{c}</option>)}</select>
              <select className="input" value={editing.risk} onChange={(e) => setEditing({ ...editing, risk: e.target.value })}><option>low</option><option>medium</option><option>high</option></select>
              <input className="input" type="number" min={30} max={7200} value={editing.timeout_s} onChange={(e) => setEditing({ ...editing, timeout_s: e.target.value })} title="Timeout (seconds)" />
            </div>
            <textarea className="input w-full font-mono text-xs h-64" placeholder={editing.platform === 'windows' ? 'PowerShell' : editing.platform === 'macos' ? 'zsh / bash (runs as root)' : 'bash'} value={editing.body} onChange={(e) => setEditing({ ...editing, body: e.target.value })} />
            <p className="text-xs text-ink-500">Tip: print <code>MISSING_COUNT=n</code> and <code>REBOOT_REQUIRED=True/False</code> so the Devices tab can show compliance.</p>
            <label className="text-sm flex items-center gap-2"><input type="checkbox" checked={!!editing.enabled} onChange={(e) => setEditing({ ...editing, enabled: e.target.checked })} /> Enabled</label>
            <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={() => setEditing(null)}>Cancel</button><button className="btn-primary" onClick={saveScript}>Save</button></div>
          </div>
        </div>
      )}
    </div>
  )
}
