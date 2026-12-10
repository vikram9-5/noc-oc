const COLOR_MAP = {
  blue:   { ring: 'ring-brand-500/15',   bg: 'bg-brand-50',   icon: 'text-brand-600',   val: 'text-slate-900', line: '#3c3fc4' },
  green:  { ring: 'ring-emerald-500/15', bg: 'bg-emerald-50', icon: 'text-emerald-600', val: 'text-slate-900', line: '#10b981' },
  red:    { ring: 'ring-red-500/15',     bg: 'bg-red-50',     icon: 'text-red-600',     val: 'text-slate-900', line: '#ef4444' },
  yellow: { ring: 'ring-amber-500/15',   bg: 'bg-amber-50',   icon: 'text-amber-600',   val: 'text-slate-900', line: '#f59e0b' },
  purple: { ring: 'ring-purple-500/15',  bg: 'bg-purple-50',  icon: 'text-purple-600',  val: 'text-slate-900', line: '#9333ea' },
}

export function statCardColor(color) {
  return (COLOR_MAP[color] || COLOR_MAP.blue).line
}

export default function StatCard({ title, value, icon: Icon, color = 'blue', subtitle, trend, sparkline, onView }) {
  const c = COLOR_MAP[color] || COLOR_MAP.blue

  return (
    <div className={`card-hover p-5 animate-slide-up ring-1 ${c.ring}`}>
      <div className="flex items-start justify-between mb-4">
        <p className="text-sm font-medium text-slate-500">{title}</p>
        <div className={`w-9 h-9 rounded-xl ${c.bg} flex items-center justify-center shrink-0`}>
          <Icon size={18} className={c.icon} />
        </div>
      </div>
      <div className="flex items-end justify-between mb-1">
        <p className={`text-3xl font-bold ${c.val} font-mono`}>{value}</p>
        {onView && (
          <button onClick={onView} className="text-xs font-medium text-brand-600 hover:text-brand-700 mb-1 shrink-0">
            View
          </button>
        )}
      </div>
      {subtitle && (
        <p className="text-xs text-slate-500">
          {Array.isArray(subtitle)
            ? subtitle.map((part, i) => (
                <span key={i}>
                  {i > 0 && <span className="text-slate-300"> · </span>}
                  <span className={part.className || ''}>{part.text}</span>
                </span>
              ))
            : subtitle}
        </p>
      )}
      {trend !== undefined && (
        <div className={`mt-2 text-xs font-medium ${trend >= 0 ? 'text-emerald-600' : 'text-red-600'}`}>
          {trend >= 0 ? '↑' : '↓'} {Math.abs(trend)}% vs last month
        </div>
      )}
      {sparkline}
    </div>
  )
}
