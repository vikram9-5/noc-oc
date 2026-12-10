import { RadialBarChart, RadialBar, ResponsiveContainer } from 'recharts'

function gaugeColor(pct) {
  if (pct == null) return '#cbd5e1'
  if (pct >= 90) return '#ef4444'
  if (pct >= 75) return '#f59e0b'
  return '#10b981'
}

// Non-percentage units (e.g. "Mbps") have no natural 0-100 ceiling, so the
// ring fill is scaled against a reasonable reference max just to give a
// sense of "some load" vs "a lot" -- the printed number is always the real
// value, never rescaled, only the ring's fill fraction is approximate.
const REFERENCE_MAX = { Mbps: 1000 }

/**
 * A single resource gauge (CPU / Memory / Disk / Network usage).
 * value === null means "no data yet" (e.g. the underlying Zabbix item key
 * doesn't match VM_QUERY_* in .env for this deployment's templates) --
 * shown as an honest empty state, never faked as 0%.
 */
export default function ResourceGauge({ label, value, icon: Icon, unit = '%' }) {
  const isPct = unit === '%'
  const max = isPct ? 100 : (REFERENCE_MAX[unit] || 100)
  const fillPct = value == null ? 0 : Math.min((value / max) * 100, 100)
  const color = gaugeColor(isPct ? value : fillPct)
  const chartData = [{ value: value ?? 0, fill: color }]

  return (
    <div className="flex flex-col items-center">
      <div className="relative w-28 h-28">
        <ResponsiveContainer width="100%" height="100%">
          <RadialBarChart
            innerRadius="72%"
            outerRadius="100%"
            data={chartData}
            startAngle={90}
            endAngle={value == null ? 90 : 90 - (360 * fillPct / 100)}
            barSize={9}
          >
            <RadialBar dataKey="value" cornerRadius={6} background={{ fill: '#eef0f6' }} />
          </RadialBarChart>
        </ResponsiveContainer>
        <div className="absolute inset-0 flex items-center justify-center">
          {value != null ? (
            <span className={`font-bold text-slate-900 font-mono ${isPct ? 'text-lg' : 'text-base'}`}>
              {value}{isPct ? '%' : ''}
            </span>
          ) : (
            <span className="text-[10px] text-slate-400 text-center px-2">No data</span>
          )}
        </div>
      </div>
      <div className="flex items-center gap-1.5 mt-2">
        {Icon && <Icon size={13} className="text-slate-400" />}
        <span className="text-xs font-medium text-slate-600">{label}</span>
      </div>
      <span className="text-[11px] text-slate-400">{isPct ? 'Average' : unit}</span>
    </div>
  )
}
