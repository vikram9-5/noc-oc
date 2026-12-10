import { PieChart, Pie, Cell, ResponsiveContainer } from 'recharts'

// Same fixed device-type accent colors as tailwind.config.js's `device.*`
// tokens, kept here as literal hex since Recharts needs real color values
// (not Tailwind class names) for its <Cell fill>.
const DEVICE_COLORS = {
  Servers: '#3c3fc4',
  Switches: '#0f9d8e',
  Firewalls: '#c2410c',
  Routers: '#7c3aed',
  'Load Balancers': '#0891b2',
  Storage: '#b45309',
  AP: '#be185d',
  'CCTV / NVR': '#15803d',
  'Other Devices': '#64748b',
}

export default function DeviceTypeDonut({ deviceTypes, total }) {
  const chartData = (deviceTypes || []).map(dt => ({
    name: dt.device_type,
    value: dt.total,
    color: DEVICE_COLORS[dt.device_type] || '#64748b',
  }))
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
        {chartData.map(d => (
          <div key={d.name} className="flex items-center justify-between gap-2 text-sm">
            <div className="flex items-center gap-2 min-w-0 flex-1">
              <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ background: d.color }} />
              <span className="text-slate-600 truncate">{d.name}</span>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              <span className="font-semibold text-slate-900 font-mono">{d.value}</span>
              <span className="text-xs text-slate-400 w-10 text-right">
                {total ? `${Math.round((d.value / total) * 100)}%` : '0%'}
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
