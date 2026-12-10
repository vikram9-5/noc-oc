import { useEffect, useState } from 'react'
import toast from 'react-hot-toast'
import { MonitorSmartphone, Globe, Download, RefreshCw } from 'lucide-react'
import { rdpApi } from '../api/client'

export default function RemoteDesktop() {
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(true)

  const load = () => {
    setLoading(true)
    rdpApi.servers()
      .then((r) => setRows(r.data))
      .catch(() => toast.error('Could not load the server list'))
      .finally(() => setLoading(false))
  }
  useEffect(load, [])

  const download = async (s) => {
    try {
      const r = await rdpApi.file(s.hostid)
      const url = URL.createObjectURL(new Blob([r.data], { type: 'application/x-rdp' }))
      const a = document.createElement('a')
      a.href = url
      a.download = `${s.name.replace(/[^A-Za-z0-9._-]+/g, '_')}.rdp`
      a.click()
      URL.revokeObjectURL(url)
    } catch {
      toast.error('Could not create the .rdp file')
    }
  }

  return (
    <div className="space-y-5">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-ink-900 flex items-center gap-2">
            <MonitorSmartphone size={24} className="text-brand-500" /> Remote Desktop
          </h1>
          <p className="text-sm text-ink-500 mt-1">
            <b>Browser</b> opens the server through Guacamole (MFA login, works from the office network).{' '}
            <b>mstsc</b> downloads a .rdp file for Windows Remote Desktop: your PC must reach the server on port 3389.
            The file contains no password.
          </p>
        </div>
        <a href="/mesh/" target="_blank" rel="noopener noreferrer" className="btn-primary flex items-center gap-2 shrink-0">
          <MonitorSmartphone size={16} /> Sysnet Central (agent remote)
        </a>
        <button onClick={load} className="btn-ghost flex items-center gap-2 shrink-0">
          <RefreshCw size={16} className={loading ? 'animate-spin' : ''} /> Refresh
        </button>
      </div>

      <div className="card overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-ink-500 border-b border-ink-100">
              <th className="py-3 px-4">Server</th>
              <th className="py-3 px-4">IP</th>
              <th className="py-3 px-4">Status</th>
              <th className="py-3 px-4 text-right">Connect</th>
            </tr>
          </thead>
          <tbody>
            {!loading && rows.length === 0 && (
              <tr><td colSpan={4} className="py-6 text-center text-ink-400">No Windows servers found.</td></tr>
            )}
            {rows.map((s) => (
              <tr key={s.hostid} className="border-b border-ink-50 hover:bg-ink-50/50">
                <td className="py-3 px-4 font-medium text-ink-900">{s.name}</td>
                <td className="py-3 px-4 font-mono text-ink-600">{s.ip}</td>
                <td className="py-3 px-4">
                  <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${
                    s.status === 'up' ? 'bg-green-100 text-green-700'
                      : s.status === 'down' ? 'bg-red-100 text-red-700' : 'bg-ink-100 text-ink-600'}`}>
                    {s.status}
                  </span>
                </td>
                <td className="py-3 px-4">
                  <div className="flex justify-end gap-2">
                    {s.guacamole ? (
                      <a href={s.guacamole} target="_blank" rel="noopener noreferrer"
                         className="btn-ghost flex items-center gap-1.5 text-xs">
                        <Globe size={14} /> Browser
                      </a>
                    ) : (
                      <span className="text-xs text-ink-400 self-center" title="Port 3389 not reachable from the gateway">
                        Browser: not set up
                      </span>
                    )}
                    <button onClick={() => download(s)} className="btn-primary flex items-center gap-1.5 text-xs">
                      <Download size={14} /> mstsc (.rdp)
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
