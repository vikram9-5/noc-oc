import { useEffect, useState } from 'react'
import toast from 'react-hot-toast'
import { ShieldCheck, ShieldOff, RotateCcw, Smartphone } from 'lucide-react'
import { authApi } from '../api/client'

const err = (e, d) => e?.response?.data?.detail || d
const relogin = () => { localStorage.removeItem('token'); localStorage.removeItem('user'); window.location.href = '/portal/login' }

// Settings -> MFA: reset my own MFA (needs a code from the current phone) and, for an admin
// signed in with MFA, reset another admin's MFA (lost phone). Every reset is audited + Wazuh alert.
export default function MfaPanel() {
  const [me, setMe] = useState(null)
  const [users, setUsers] = useState([])
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const myEmail = (() => { try { return JSON.parse(localStorage.getItem('user') || '{}').email } catch { return '' } })()

  const load = () => {
    authApi.mfaStatus().then((r) => setMe(r.data)).catch(() => setMe({ enrolled: false }))
    authApi.mfaUsers().then((r) => setUsers(r.data)).catch(() => setUsers([]))
  }
  useEffect(load, [])

  const resetMine = async () => {
    if (code.length !== 6) return toast.error('Enter the 6-digit code from your current phone')
    setBusy(true)
    try {
      await authApi.mfaDisable(code)
      toast.success('MFA removed. Log in again, then open Patch & Scripts to scan the new QR code.')
      setTimeout(relogin, 1500)
    } catch (e) { toast.error(err(e, 'Wrong code')) } finally { setBusy(false) }
  }

  const resetOther = async (u) => {
    const typed = window.prompt(`Reset MFA for ${u.email}?\n\nUse this only when their phone is lost or changed. They must set up MFA again at next login.\nType the email to confirm:`)
    if (typed == null) return
    if (typed.trim().toLowerCase() !== u.email.toLowerCase()) return toast.error('Email did not match. Nothing changed.')
    try { await authApi.mfaReset(u.id); toast.success(`MFA reset for ${u.email}`); load() }
    catch (e) {
      const d = e?.response?.data?.detail
      if (d === 'MFA_REQUIRED_FOR_RESET') toast.error('Your own session must be signed in with MFA to reset another admin.')
      else toast.error(err(e, 'Reset failed'))
    }
  }

  return (
    <div className="space-y-5">
      <div className="card p-5 space-y-3 max-w-2xl">
        <h2 className="text-lg font-semibold flex items-center gap-2"><Smartphone size={18} className="text-brand-500" /> My MFA</h2>
        {!me ? <p className="text-sm text-slate-500">Checking…</p> : !me.enrolled ? (
          <p className="text-sm text-slate-600">MFA is not set up. Open <b>Patch &amp; Scripts → Set up MFA</b> and scan the QR code.</p>
        ) : (
          <>
            <p className="text-sm text-slate-600">
              <b>New phone?</b> If the old phone still works you can move the account in the authenticator app (export / transfer),
              or reset here: enter a code from the <b>old</b> phone, then scan a new QR code after logging in again.
            </p>
            <div className="flex gap-2 items-center">
              <input className="input w-40 tracking-widest text-center" maxLength={6} inputMode="numeric" placeholder="123456"
                value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} />
              <button className="btn-primary flex items-center gap-2" onClick={resetMine} disabled={busy || code.length !== 6}>
                <RotateCcw size={15} /> Reset my MFA
              </button>
            </div>
            <p className="text-xs text-slate-500">Old phone lost? Ask another admin to reset it below.</p>
          </>
        )}
      </div>

      <div className="card overflow-x-auto max-w-3xl">
        <div className="px-5 pt-4 pb-2">
          <h2 className="text-lg font-semibold flex items-center gap-2"><ShieldCheck size={18} className="text-brand-500" /> Admin MFA status</h2>
          <p className="text-xs text-slate-500">Resetting another admin needs your own session signed in with MFA. You cannot reset yourself here.</p>
        </div>
        <table className="w-full text-sm">
          <thead><tr className="text-left text-slate-500 border-b border-slate-100">
            <th className="py-2 px-5">Admin</th><th className="py-2 px-5">MFA</th><th className="py-2 px-5 text-right">Action</th></tr></thead>
          <tbody>{users.map((u) => (
            <tr key={u.id} className="border-b border-slate-50">
              <td className="py-2 px-5">{u.full_name || u.email}<div className="text-xs text-slate-400">{u.email}</div></td>
              <td className="py-2 px-5">{u.mfa
                ? <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-green-100 text-green-700">on</span>
                : <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-slate-100 text-slate-600">off</span>}</td>
              <td className="py-2 px-5 text-right">
                {u.email === myEmail ? <span className="text-xs text-slate-400">you</span> : u.mfa ? (
                  <button className="btn-ghost text-xs inline-flex items-center gap-1.5 text-red-600" onClick={() => resetOther(u)}>
                    <ShieldOff size={14} /> Reset MFA
                  </button>) : '—'}
              </td>
            </tr>))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
