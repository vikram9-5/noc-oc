import { useEffect, useRef, useState } from 'react'
import { assistantApi } from '../api/client'
import { Bot, User, Send, Square, Trash2, Wrench } from 'lucide-react'

const SUGGESTIONS = [
  'What are the current open problems?',
  'Which hosts are down right now?',
  'Give me all metrics of DB01',
  'Is DB01 healthy?',
]

const TOOL_LABELS = {
  list_open_problems: 'Checking open problems',
  check_host: 'Looking up host',
  hosts_overview: 'Counting devices',
  host_report: 'Collecting all metrics of the host',
}

// The model answers in light markdown; render **bold** and bullet lines
// without pulling in a markdown library (React escapes everything else).
function MessageText({ text }) {
  return (
    <div className="space-y-1">
      {text.split('\n').map((line, i) => {
        const bullet = /^\s*([-*•]|\d+\.)\s+/.test(line)
        const body = line.replace(/^\s*[-*•]\s+/, '')
        const parts = body.split(/\*\*(.+?)\*\*/g)
        const content = parts.map((p, j) => (j % 2 ? <strong key={j}>{p}</strong> : p))
        if (!line.trim()) return <div key={i} className="h-1" />
        return bullet
          ? <div key={i} className="flex gap-2"><span className="text-brand-500">•</span><span>{content}</span></div>
          : <p key={i}>{content}</p>
      })}
    </div>
  )
}

export default function Assistant() {
  const [messages, setMessages] = useState([])   // {role, content, error?}
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const abortRef = useRef(null)
  const endRef = useRef(null)

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages, status])
  useEffect(() => () => abortRef.current?.abort(), [])

  const send = async (text) => {
    const q = (text ?? input).trim()
    if (!q || busy) return
    const history = messages.filter(m => !m.error && m.content).map(({ role, content }) => ({ role, content }))
    setInput('')
    setBusy(true)
    setStatus('Thinking…')
    setMessages(m => [...m, { role: 'user', content: q }, { role: 'assistant', content: '' }])

    const update = (fn) => setMessages(m => {
      const copy = [...m]
      copy[copy.length - 1] = fn(copy[copy.length - 1])
      return copy
    })

    const ctrl = new AbortController()
    abortRef.current = ctrl
    try {
      await assistantApi.chat(q, history, (ev) => {
        if (ev.type === 'token') {
          setStatus('')
          update(last => ({ ...last, content: last.content + ev.text }))
        } else if (ev.type === 'tool') {
          setStatus(`${TOOL_LABELS[ev.name] || 'Fetching data'}…`)
        } else if (ev.type === 'error') {
          update(last => ({ ...last, content: ev.message, error: true }))
        }
      }, ctrl.signal)
    } catch (e) {
      if (e.name !== 'AbortError') update(last => ({ ...last, content: 'Connection lost. Please try again.', error: true }))
    }
    update(last => (last.content ? last : { ...last, content: 'Stopped.', error: true }))
    setBusy(false)
    setStatus('')
    abortRef.current = null
  }

  const stop = () => abortRef.current?.abort()

  return (
    <div className="flex flex-col h-[calc(100vh-9rem)] animate-fade-in">
      <div className="flex items-start justify-between mb-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <Bot className="text-brand-500" size={22} /> AI Assistant
          </h1>
          <p className="text-sm text-slate-500 mt-0.5">
            Ask about your devices, open problems and availability — answers come from live monitoring data
          </p>
        </div>
        {messages.length > 0 && (
          <button onClick={() => setMessages([])} disabled={busy} className="btn-ghost text-sm disabled:opacity-40">
            <Trash2 size={14} /> Clear
          </button>
        )}
      </div>

      <div className="card flex-1 flex flex-col overflow-hidden">
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {messages.length === 0 && (
            <div className="h-full flex flex-col items-center justify-center text-center">
              <Bot className="w-10 h-10 text-slate-400 mb-3" />
              <p className="text-slate-600 font-medium">How can I help?</p>
              <p className="text-xs text-slate-500 mt-1 mb-4">You can ask in English or Hindi.</p>
              <div className="flex flex-wrap justify-center gap-2 max-w-xl">
                {SUGGESTIONS.map(s => (
                  <button key={s} onClick={() => send(s)}
                          className="px-3 py-1.5 text-sm rounded-full border border-surface-600 text-slate-600 hover:border-brand-400 hover:text-brand-600 transition-colors">
                    {s}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((m, i) => (
            <div key={i} className={`flex gap-3 ${m.role === 'user' ? 'justify-end' : ''}`}>
              {m.role === 'assistant' && (
                <div className="w-8 h-8 rounded-full bg-brand-500/10 flex items-center justify-center shrink-0">
                  <Bot size={16} className="text-brand-500" />
                </div>
              )}
              <div className={`max-w-[80%] rounded-2xl px-4 py-2.5 text-sm leading-relaxed ${
                m.role === 'user'
                  ? 'bg-brand-500 text-white'
                  : m.error
                    ? 'bg-red-50 text-red-700 border border-red-100'
                    : 'bg-surface-700 text-slate-800'
              }`}>
                {m.content
                  ? (m.role === 'user' ? m.content : <MessageText text={m.content} />)
                  : (
                    <span className="flex items-center gap-2 text-slate-500">
                      {status.startsWith('Thinking') ? (
                        <span className="flex gap-1">
                          <span className="w-1.5 h-1.5 rounded-full bg-slate-400 animate-bounce" />
                          <span className="w-1.5 h-1.5 rounded-full bg-slate-400 animate-bounce [animation-delay:150ms]" />
                          <span className="w-1.5 h-1.5 rounded-full bg-slate-400 animate-bounce [animation-delay:300ms]" />
                        </span>
                      ) : <Wrench size={13} className="animate-pulse" />}
                      {status}
                    </span>
                  )}
              </div>
              {m.role === 'user' && (
                <div className="w-8 h-8 rounded-full bg-surface-700 flex items-center justify-center shrink-0">
                  <User size={16} className="text-slate-500" />
                </div>
              )}
            </div>
          ))}
          <div ref={endRef} />
        </div>

        <form onSubmit={(e) => { e.preventDefault(); send() }}
              className="border-t border-surface-600 p-3 flex gap-2">
          <input
            className="input flex-1"
            placeholder="Ask about your infrastructure…"
            value={input}
            maxLength={500}
            onChange={(e) => setInput(e.target.value)}
            disabled={busy}
          />
          {busy ? (
            <button type="button" onClick={stop} className="btn-danger">
              <Square size={14} /> Stop
            </button>
          ) : (
            <button type="submit" disabled={!input.trim()} className="btn-primary disabled:opacity-40">
              <Send size={14} /> Send
            </button>
          )}
        </form>
      </div>
      <p className="text-[11px] text-slate-400 mt-2 text-center">
        AI answers can be wrong — check the Incidents and Dashboard pages for exact figures. The assistant can only read data, not change anything.
      </p>
    </div>
  )
}
