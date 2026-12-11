import { useMemo, useState } from 'react'
import { ArrowUpDown, ArrowUp, ArrowDown } from 'lucide-react'
import { STATUS, pctUp } from '../lib/status'

const COLS = [
  { key: 'device_type', label: 'Device type' },
  { key: 'total', label: 'Total', num: true },
  { key: 'up', label: 'Up', num: true },
  { key: 'down', label: 'Down', num: true },
  { key: 'unknown', label: 'Unknown', num: true },
  { key: 'pct', label: 'Up %', num: true, title: 'up ÷ total' },
]

export default function DeviceTypeTable({ rows, onOpen }) {
  const [sort, setSort] = useState({ key: 'down', dir: -1 })
  const data = useMemo(() => rows.map(r => ({ ...r, pct: pctUp(r.up, r.total) ?? 0 }))
    .sort((a, b) => {
      const x = a[sort.key], y = b[sort.key]
      const c = typeof x === 'string' ? x.localeCompare(y) : x - y
      return c * sort.dir || b.total - a.total
    }), [rows, sort])
  const sum = k => rows.reduce((s, r) => s + r[k], 0)
  const T = sum('total'), Up = sum('up')
  const head = c => {
    const on = sort.key === c.key
    const I = on ? (sort.dir > 0 ? ArrowUp : ArrowDown) : ArrowUpDown
    return (
      <th key={c.key} aria-sort={on ? (sort.dir > 0 ? 'ascending' : 'descending') : 'none'} className={c.num ? 'text-right' : ''}>
        <button type="button" title={c.title || `Sort by ${c.label}`}
          onClick={() => setSort(s => ({ key: c.key, dir: s.key === c.key ? -s.dir : (c.num ? -1 : 1) }))}
          className="inline-flex items-center gap-1 uppercase hover:text-ink-900">
          {c.label}<I size={11} className={on ? '' : 'opacity-40'} />
        </button>
      </th>
    )
  }
  return (
    <div className="table-container">
      <table className="table table-compact">
        <thead><tr>{COLS.map(head)}</tr></thead>
        <tbody>
          {data.map(r => (
            <tr key={r.device_type} className="cursor-pointer" onClick={() => onOpen(r.device_type)} tabIndex={0}
                onKeyDown={e => e.key === 'Enter' && onOpen(r.device_type)} title={`Open ${r.device_type} hosts`}>
              <td className="font-medium text-ink-900 max-w-[140px] truncate" title={r.device_type}>{r.device_type}</td>
              <td className="text-right tabular-nums">{r.total}</td>
              <td className={`text-right tabular-nums ${STATUS.up.text}`}>{r.up}</td>
              <td className={`text-right tabular-nums ${r.down ? STATUS.down.text + ' font-semibold' : 'text-ink-500'}`}>{r.down}</td>
              <td className={`text-right tabular-nums ${r.unknown ? STATUS.unknown.text : 'text-ink-500'}`}>{r.unknown}</td>
              <td className="text-right tabular-nums font-medium">{r.total ? `${r.pct}%` : '—'}</td>
            </tr>
          ))}
          <tr className="font-semibold">
            <td>Total</td>
            <td className="text-right tabular-nums">{T}</td>
            <td className={`text-right tabular-nums ${STATUS.up.text}`}>{Up}</td>
            <td className={`text-right tabular-nums ${STATUS.down.text}`}>{sum('down')}</td>
            <td className={`text-right tabular-nums ${STATUS.unknown.text}`}>{sum('unknown')}</td>
            <td className="text-right tabular-nums">{T ? `${pctUp(Up, T)}%` : '—'}</td>
          </tr>
        </tbody>
      </table>
      <p className="text-[11px] text-ink-500 mt-2">Up % = up ÷ total. Unknown hosts count as not up. Click a row for the host list.</p>
    </div>
  )
}
