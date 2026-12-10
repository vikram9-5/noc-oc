import { useEffect, useRef, useState } from 'react'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'
import { TerminalSquare, Plug, PlugZap } from 'lucide-react'

// Web SSH (PuTTY in the browser). Credentials go straight to the API over the
// WebSocket once, for the SSH login; nothing is stored in the browser.
export default function SSHTerminal() {
  const [host, setHost] = useState('')
  const [port, setPort] = useState('22')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [auth, setAuth] = useState('password')
  const [privateKey, setPrivateKey] = useState('')
  const [keyName, setKeyName] = useState('')
  const [passphrase, setPassphrase] = useState('')
  const [connected, setConnected] = useState(false)
  const termEl = useRef(null)
  const term = useRef(null)
  const fit = useRef(null)
  const ws = useRef(null)

  useEffect(() => {
    const t = new Terminal({
      cursorBlink: true, fontSize: 14, scrollback: 5000,
      fontFamily: 'Consolas, "Courier New", monospace',
      theme: { background: '#0b1020' },
    })
    const f = new FitAddon()
    t.loadAddon(f)
    t.open(termEl.current)
    f.fit()
    t.writeln('Enter IP, username and password above, then click Connect.')
    t.onData(d => {
      if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(JSON.stringify({ type: 'data', data: d }))
    })
    term.current = t
    fit.current = f
    const onResize = () => {
      f.fit()
      if (ws.current?.readyState === WebSocket.OPEN)
        ws.current.send(JSON.stringify({ type: 'resize', cols: t.cols, rows: t.rows }))
    }
    window.addEventListener('resize', onResize)
    return () => { window.removeEventListener('resize', onResize); ws.current?.close(); t.dispose() }
  }, [])

  const loadKeyFile = (e) => {
    const f = e.target.files?.[0]
    if (!f) return
    const r = new FileReader()
    r.onload = () => { setPrivateKey(String(r.result || '')); setKeyName(f.name) }
    r.readAsText(f)
    e.target.value = ''
  }

  const connect = (e) => {
    e.preventDefault()
    if (!host || !username) return
    const t = term.current
    t.reset()
    fit.current.fit()
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const token = localStorage.getItem('token') || ''
    const sock = new WebSocket(`${proto}://${window.location.host}/api/ssh/ws?token=${encodeURIComponent(token)}`)
    sock.onopen = () => {
      sock.send(JSON.stringify({ host: host.trim(), port: Number(port) || 22, username: username.trim(), auth, password: auth === 'password' ? password : '', private_key: auth === 'key' ? privateKey : '', passphrase: auth === 'key' ? passphrase : '', cols: t.cols, rows: t.rows }))
      setPassword(''); setPassphrase('')
      setConnected(true)
      t.focus()
    }
    sock.onmessage = ev => t.write(ev.data)
    sock.onclose = () => { setConnected(false); t.writeln('\r\n[disconnected]') }
    sock.onerror = () => t.writeln('\r\n[connection error]')
    ws.current = sock
  }

  const disconnect = () => ws.current?.close()

  const input = 'border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500'

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <TerminalSquare className="w-6 h-6 text-blue-600" />
        <h1 className="text-2xl font-semibold text-gray-800">SSH Terminal</h1>
      </div>

      <form onSubmit={connect} className="bg-white rounded-lg shadow p-4 flex flex-wrap items-end gap-3">
        <label className="flex flex-col text-xs text-gray-600">IP / Host
          <input className={`${input} w-48`} value={host} onChange={e => setHost(e.target.value)} placeholder="10.20.31.10" disabled={connected} required />
        </label>
        <label className="flex flex-col text-xs text-gray-600">Port
          <input className={`${input} w-20`} value={port} onChange={e => setPort(e.target.value)} disabled={connected} />
        </label>
        <label className="flex flex-col text-xs text-gray-600">Username
          <input className={`${input} w-40`} value={username} onChange={e => setUsername(e.target.value)} disabled={connected} required autoComplete="off" />
        </label>
        <label className="flex flex-col text-xs text-gray-600">Login with
          <select className={`${input} w-36`} value={auth} onChange={e => setAuth(e.target.value)} disabled={connected}>
            <option value="password">Password</option>
            <option value="key">Private key</option>
          </select>
        </label>
        {auth === 'password' ? (
          <label className="flex flex-col text-xs text-gray-600">Password
            <input type="password" className={`${input} w-40`} value={password} onChange={e => setPassword(e.target.value)} disabled={connected} autoComplete="new-password" />
          </label>
        ) : (
          <>
            <label className="flex flex-col text-xs text-gray-600">Private key file
              <span className={`${input} w-56 flex items-center gap-2 cursor-pointer bg-gray-50 ${connected ? 'opacity-50' : ''}`}>
                <input type="file" className="hidden" onChange={loadKeyFile} disabled={connected} />
                <span className="truncate">{keyName || 'Choose file (id_rsa, .pem)'}</span>
              </span>
            </label>
            <label className="flex flex-col text-xs text-gray-600">Passphrase (if any)
              <input type="password" className={`${input} w-36`} value={passphrase} onChange={e => setPassphrase(e.target.value)} disabled={connected} autoComplete="new-password" />
            </label>
          </>
        )}
        {connected ? (
          <button type="button" onClick={disconnect} className="flex items-center gap-1 bg-red-600 hover:bg-red-700 text-white px-4 py-2 rounded-md text-sm">
            <PlugZap className="w-4 h-4" /> Disconnect
          </button>
        ) : (
          <button type="submit" className="flex items-center gap-1 bg-blue-600 hover:bg-blue-700 text-white px-4 py-2 rounded-md text-sm">
            <Plug className="w-4 h-4" /> Connect
          </button>
        )}
        <span className="text-xs text-gray-400 ml-auto">Password / key is not saved on the server. Every session is audit-logged.</span>
        {auth === 'key' && !connected && (
          <textarea className={`${input} w-full font-mono text-xs h-24`} value={privateKey}
            onChange={e => { setPrivateKey(e.target.value); setKeyName(e.target.value ? 'pasted key' : '') }}
            placeholder={'...or paste the private key here:\n-----BEGIN OPENSSH PRIVATE KEY-----\n...'} spellCheck={false} />
        )}
      </form>

      <div className="rounded-lg overflow-hidden shadow bg-[#0b1020] p-2">
        <div ref={termEl} style={{ height: 'calc(100vh - 290px)', minHeight: 360 }} />
      </div>
    </div>
  )
}
