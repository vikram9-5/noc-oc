// Fixed status colours, used by every status element on the dashboard.
// Up = green, Down = red, Unknown = amber, Maintenance = blue. Never reuse
// these for decoration or chart series identity.
export const STATUS = {
  up:          { label: 'Up',          hex: '#12b76a', text: 'text-emerald-700', bg: 'bg-emerald-50', border: 'border-emerald-200', dot: 'bg-emerald-500' },
  down:        { label: 'Down',        hex: '#d92d20', text: 'text-red-700',     bg: 'bg-red-50',     border: 'border-red-200',     dot: 'bg-red-600' },
  unknown:     { label: 'Unknown',     hex: '#f79009', text: 'text-amber-800',   bg: 'bg-amber-50',   border: 'border-amber-200',   dot: 'bg-amber-500' },
  maintenance: { label: 'Maintenance', hex: '#1570ef', text: 'text-blue-700',    bg: 'bg-blue-50',    border: 'border-blue-200',    dot: 'bg-blue-600' },
}
// up / total (what the operator asked for: unknown hosts count against it)
export const pctUp = (up, total) => total ? Math.round((up / total) * 1000) / 10 : null
// share of hosts whose state is actually known (up or down)
export const coverage = (total, unknown) => total ? Math.round(((total - unknown) / total) * 1000) / 10 : null
// SLA tone vs target: at/above target = ok; within 0.5 pt = warn; else breach
export function slaTone(actual, target) {
  if (actual == null || target == null) return 'none'
  if (actual >= target) return 'ok'
  if (target - actual <= 0.5) return 'warn'
  return 'breach'
}
