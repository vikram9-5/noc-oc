import { LineChart, Line, ResponsiveContainer } from 'recharts'

/**
 * Tiny inline trend line for stat cards / table rows. `data` is a plain
 * array of numbers (real observed values, see lib/history.js) -- renders
 * nothing meaningful until at least 2 points exist.
 */
export default function Sparkline({ data, color = '#3c3fc4', height = 28 }) {
  if (!data || data.length < 2) return <div style={{ height }} />
  const chartData = data.map((v, i) => ({ i, v }))
  return (
    <div style={{ width: '100%', height }}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={chartData} margin={{ top: 2, right: 2, bottom: 2, left: 2 }}>
          <Line type="monotone" dataKey="v" stroke={color} strokeWidth={1.75} dot={false} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}
