import { MonitorSmartphone, ShieldCheck, Video, UserCheck, ExternalLink } from 'lucide-react'

// Remote access is done only through Sysnet Central (MeshCentral agent): user consent,
// session recording and MFA. The Guacamole browser RDP list and the mstsc (.rdp) download
// were removed on 2026-12-11.
export default function RemoteDesktop() {
  const point = (Icon, title, text) => (
    <div className="flex gap-3">
      <Icon size={20} className="text-brand-500 shrink-0 mt-0.5" />
      <div><div className="font-medium text-ink-900">{title}</div><div className="text-sm text-ink-500">{text}</div></div>
    </div>
  )
  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-bold text-ink-900 flex items-center gap-2">
          <MonitorSmartphone size={24} className="text-brand-500" /> Remote Desktop
        </h1>
        <p className="text-sm text-ink-500 mt-1">All remote access goes through <b>Sysnet Central</b>.</p>
      </div>
      <div className="card p-6 space-y-5 max-w-3xl">
        <div className="grid md:grid-cols-3 gap-5">
          {point(UserCheck, 'User consent', 'The user sees a prompt and must allow the session.')}
          {point(Video, 'Recorded', 'Desktop sessions are recorded and kept for 30 days.')}
          {point(ShieldCheck, 'MFA', 'Login needs your password and authenticator code.')}
        </div>
        <a href="/mesh/" target="_blank" rel="noopener noreferrer" className="btn-primary inline-flex items-center gap-2">
          <MonitorSmartphone size={16} /> Open Sysnet Central <ExternalLink size={14} />
        </a>
        <p className="text-xs text-ink-400">Device not listed? Install the Sysnet Central agent on it from the device group page.</p>
      </div>
    </div>
  )
}
