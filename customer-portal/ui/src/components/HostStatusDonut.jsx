import { STATUS } from '../lib/status'
import { PieChart, Pie, Cell, ResponsiveContainer } from 'recharts'

const SLICES = [
  { key: 'up',          label: 'Up',          color: STATUS.up.hex },
  { key: 'down',        label: 'Down',        color: STATUS.down.hex },
  { key: 'unreachable', label: 'Unknown',     color: STATUS.unknown.hex },
  { key: 'maintenance', label: 'Maintenance', color: STATUS.maintenance.hex },
]

export default function HostStatusDonut({ data, total }) {
  const chartData = SLICES.map(s => ({ name: s.label, value: data?.[s.key] ?? 0, color: s.color }))
  const hasData = chartData.some(d => d.value > 0)

  return (
    <div className="flex items-center gap-6">
      <div className="relative w-40 h-40 shrink-0">
        <ResponsiveContainer width="100%" height="100%">
          <PieChart>
            <Pie
              data={hasData ? chartData : [{ name: 'No data', value: 1, color: '#e2e8f0' }]}
              dataKey="value"
              innerRadius={52}
              outerRadius={72}
              startAngle={90}
              endAngle={-270}
              paddingAngle={hasData ? 2 : 0}
              stroke="none"
            >
              {(hasData ? chartData : [{ color: '#e2e8f0' }]).map((entry, i) => (
                <Cell key={i} fill={entry.color} />
              ))}
            </Pie>
          </PieChart>
        </ResponsiveContainer>
        <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
          <span className="text-2xl font-bold text-slate-900 font-mono">{total ?? 0}</span>
          <span className="text-[11px] text-slate-500">Total Hosts</span>
        </div>
      </div>
      <div className="flex-1 space-y-2.5">
        {SLICES.map(s => (
          <div key={s.key} className="flex items-center justify-between text-sm">
            <div className="flex items-center gap-2">
              <span className="w-2.5 h-2.5 rounded-full" style={{ background: s.color }} />
              <span className="text-slate-600">{s.label}</span>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="font-semibold text-slate-900 font-mono">{data?.[s.key] ?? 0}</span>
              <span className="text-xs text-slate-400 w-10 text-right">
                {total ? `${Math.round(((data?.[s.key] ?? 0) / total) * 100)}%` : '0%'}
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
