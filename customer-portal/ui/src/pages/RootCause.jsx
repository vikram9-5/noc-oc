import { useEffect, useState } from 'react'
import { incidentsApi } from '../api/client'
import { GitMerge, RefreshCw, Zap, CornerDownRight, Activity } from 'lucide-react'
import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer } from 'recharts'

function EvidenceChart({ evidence, metricLabel }) {
  if (!evidence || evidence.length === 0) return null
  const data = evidence.map(p => ({
    t: new Date(p.timestamp * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
    v: p.value,
  }))
  return (
    <div className="px-4 py-3 bg-surface-700/30 border-b border-red-100">
      <p className="text-[11px] font-medium text-slate-500 mb-1 flex items-center gap-1.5">
        <Activity size={12} /> {metricLabel} on cause host
      </p>
      <div className="h-16">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={data} margin={{ top: 2, right: 4, left: 4, bottom: 0 }}>
            <defs>
              <linearGradient id="rcaEvidence" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#ef4444" stopOpacity={0.35} />
                <stop offset="100%" stopColor="#ef4444" stopOpacity={0} />
              </linearGradient>
            </defs>
            <XAxis dataKey="t" hide />
            <YAxis hide domain={[0, 'dataMax']} />
            <Tooltip
              contentStyle={{ fontSize: 11, borderRadius: 8 }}
              formatter={(v) => [`${v}%`, 'value']}
              labelFormatter={(l) => l}
            />
            <Area type="monotone" dataKey="v" stroke="#ef4444" strokeWidth={1.5}
                  fill="url(#rcaEvidence)" isAnimationActive={false} />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

export default function RootCause() {
  const [groups, setGroups] = useState([])
  const [loading, setLoading] = useState(true)

  const load = async () => {
    setLoading(true)
    try {
      const { data } = await incidentsApi.rca()
      setGroups(data)
    } catch { setGroups([]) }
    setLoading(false)
  }

  useEffect(() => { load() }, [])

  return (
    <div className="space-y-5 animate-fade-in">
      <div className="flex items-start justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <GitMerge className="text-brand-500" size={22} /> Root Cause Analysis
          </h1>
          <p className="text-sm text-slate-500 mt-0.5">
            Active Firewall/Switch outages paired with the downstream problems they likely caused
          </p>
        </div>
        <button onClick={load} className="btn-ghost text-sm">
          <RefreshCw size={14} /> Refresh
        </button>
      </div>

      {loading ? (
        <div className="card flex items-center justify-center h-48">
          <div className="animate-spin rounded-full h-8 w-8 border-2 border-brand-500 border-t-transparent" />
        </div>
      ) : groups.length === 0 ? (
        <div className="card text-center py-16">
          <GitMerge className="w-10 h-10 text-slate-600 mx-auto mb-3" />
          <p className="text-slate-400">No correlated root causes right now</p>
          <p className="text-xs text-slate-500 mt-1">
            This view only shows a link when a network-layer outage and a downstream
            availability problem overlap in time — no active infra outage means nothing to show.
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {groups.map(g => (
            <div key={g.cause.id} className="card p-0 overflow-hidden">
              {/* Cause */}
              <div className="flex items-center gap-3 px-4 py-3 bg-red-50 border-b border-red-100">
                <Zap className="text-red-500 shrink-0" size={18} />
                <div className="flex-1 min-w-0">
                  <p className="text-xs font-semibold text-red-600 uppercase tracking-wide">Probable Root Cause</p>
                  <p className="text-sm font-medium text-slate-800 truncate" title={g.cause.problem}>
                    {g.cause.problem}
                  </p>
                </div>
                <div className="text-right shrink-0">
                  <p className="font-mono text-xs font-semibold text-slate-700">{g.cause.host}</p>
                  <p className="font-mono text-xs text-slate-400">{g.cause.started_at}</p>
                </div>
              </div>

              {/* Evidence */}
              <EvidenceChart evidence={g.evidence} metricLabel={g.evidence_metric} />

              {/* Symptoms */}
              <div className="divide-y divide-surface-600">
                {g.symptoms.map(s => (
                  <div key={s.id} className="flex items-center gap-3 px-4 py-2.5 pl-8">
                    <CornerDownRight className="text-slate-400 shrink-0" size={15} />
                    <div className="flex-1 min-w-0">
                      <p className="text-sm text-slate-700 truncate" title={s.problem}>{s.problem}</p>
                    </div>
                    <div className="text-right shrink-0">
                      <p className="font-mono text-xs text-slate-600">{s.host}</p>
                      <p className="font-mono text-xs text-slate-400">{s.started_at}</p>
                    </div>
                  </div>
                ))}
              </div>
              <div className="px-4 py-1.5 bg-surface-700/50 text-xs text-slate-500">
                {g.symptoms.length} downstream problem{g.symptoms.length !== 1 ? 's' : ''} likely caused by this
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
