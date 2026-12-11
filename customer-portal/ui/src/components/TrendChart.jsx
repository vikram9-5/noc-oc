import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from 'recharts'
import { format } from 'date-fns'
import { STATUS } from '../lib/status'

/** Stacked 24 h host-status history from /api/dashboard/trend (recorded snapshots). */
export default function TrendChart({ trend, height = 220 }) {
  const pts = (trend?.points || []).map(p => ({ ...p, t: new Date(p.ts).getTime() }))
  if (pts.length < 2) {
    return (
      <div className="flex flex-col items-center justify-center text-center text-sm text-ink-500 border border-dashed border-ink-300 rounded-xl" style={{ height }}>
        <p className="font-medium">Collecting history</p>
        <p className="text-xs mt-1 max-w-xs">
          The portal records host status every {trend?.interval_minutes ?? 5} minutes.
          {trend?.recording_since ? ` Recording since ${format(new Date(trend.recording_since), 'd MMM, HH:mm')}.` : ' The first point appears within a few minutes.'}
          {' '}No values are shown until real data exists.
        </p>
      </div>
    )
  }
  return (
    <div style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={pts} margin={{ top: 4, right: 8, bottom: 0, left: -12 }}>
          <CartesianGrid stroke="#e4e7ec" vertical={false} />
          <XAxis dataKey="t" type="number" domain={['dataMin', 'dataMax']} scale="time"
                 tickFormatter={t => format(t, 'HH:mm')} tick={{ fontSize: 11, fill: '#667085' }} minTickGap={40} />
          <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: '#667085' }} width={40} />
          <Tooltip labelFormatter={t => format(t, 'd MMM HH:mm')} contentStyle={{ fontSize: 12, borderRadius: 8 }} />
          {['up', 'maintenance', 'unknown', 'down'].map(k => (
            <Area key={k} type="stepAfter" dataKey={k} name={STATUS[k].label} stackId="1"
                  stroke={STATUS[k].hex} fill={STATUS[k].hex} fillOpacity={0.35} isAnimationActive={false} />
          ))}
        </AreaChart>
      </ResponsiveContainer>
    </div>
  )
}

/** Tiny real sparkline of one series from the recorded trend (e.g. down count of a device type). */
export function TrendSpark({ values, color, height = 26 }) {
  if (!values || values.length < 2) return <div style={{ height }} className="text-[10px] text-ink-500 flex items-end">24h trend: collecting…</div>
  const max = Math.max(1, ...values), w = 100, h = 24
  const d = values.map((v, i) => `${(i / (values.length - 1)) * w},${h - (v / max) * (h - 2) - 1}`).join(' ')
  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" style={{ width: '100%', height }} aria-hidden="true">
      <polyline points={d} fill="none" stroke={color} strokeWidth="1.6" vectorEffect="non-scaling-stroke" />
    </svg>
  )
}
