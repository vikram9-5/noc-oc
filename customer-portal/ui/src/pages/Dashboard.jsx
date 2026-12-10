import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { dashboardApi, incidentsApi, ticketsApi } from '../api/client'
import StatCard, { statCardColor } from '../components/StatCard'
import HostStatusDonut from '../components/HostStatusDonut'
import DeviceTypeDonut from '../components/DeviceTypeDonut'
import HostListModal from '../components/HostListModal'
import ResourceGauge from '../components/ResourceGauge'
import Sparkline from '../components/Sparkline'
import { useHistory } from '../lib/history'
import {
  Server, Network, ShieldAlert, RouterIcon, Waypoints, HardDrive, LayoutGrid, Boxes,
  TrendingUp, CheckCircle, Clock, Cpu, MemoryStick, Wifi, MapPin, Monitor, Globe, Lock,
  ArrowDown, ArrowUp, Video, Download, ChevronDown, ChevronRight,
} from 'lucide-react'
import { format, parseISO } from 'date-fns'

const REFRESH_MS = 60000

const SEVERITY_COLORS = {
  Disaster: 'badge-red', High: 'badge-red', Average: 'badge-yellow',
  Warning: 'badge-yellow', Information: 'badge-blue', 'Not classified': 'badge-gray',
}

const DEVICE_ICONS = {
  Servers: Server, Switches: Network, Firewalls: ShieldAlert, Routers: RouterIcon,
  'Load Balancers': Waypoints, Storage: HardDrive, AP: Wifi, 'Other Devices': Boxes,
}

const RESOURCE_ICONS = { 'CPU Usage': Cpu, 'Memory Usage': MemoryStick, 'Disk Usage': HardDrive, 'Network Usage': Wifi }

// Fixed set + order + identity color for the top stat row -- matches the
// approved reference layout. Color is a stable per-category identity (not
// derived from current up/down health, which used to make a card flip
// red/green on every refresh).
const TOP_CARDS = [
  { type: 'Servers',      color: 'purple' },
  { type: 'Switches',     color: 'purple' },
  { type: 'Firewalls',    color: 'red' },
  { type: 'AP',           color: 'green' },
]

function fmtTime(s) {
  if (!s) return '—'
  try { return format(parseISO(s.replace(' ', 'T')), 'h:mm a') } catch { return s }
}

export default function Dashboard() {
  const user = JSON.parse(localStorage.getItem('user') || '{}')
  const nvrOnly = !user.is_admin && !!user.tenant?.nvr_only
  const [stats, setStats] = useState(null)
  const [activeProblems, setActiveProblems] = useState([])
  const [recentTickets, setRecentTickets] = useState([])
  const [recentEvents, setRecentEvents] = useState([])
  const [nvrs, setNvrs] = useState([])
  const [loading, setLoading] = useState(true)
  const [viewDeviceType, setViewDeviceType] = useState(null) // null = modal closed, 'all' | device_type = open

  const load = useCallback(async () => {
    if (nvrOnly) {
      // NVR-only account: the API refuses the other dashboard calls
      try {
        const r = await dashboardApi.nvr()
        setNvrs(r.data || [])
        window.dispatchEvent(new CustomEvent('portal:updated'))
      } catch { /* keep last good data */ }
      setLoading(false)
      return
    }
    try {
      // NVR table loads on its own so a slow/failed fetch never blanks the dashboard
      dashboardApi.nvr().then(r => setNvrs(r.data || [])).catch(() => {})
      const [s, p, t, ev] = await Promise.all([
        dashboardApi.get(),
        incidentsApi.active(),
        ticketsApi.list({ limit: 4 }),
        incidentsApi.list({ days: 1 }),
      ])
      setStats(s.data)
      setActiveProblems(p.data.slice(0, 8))
      setRecentTickets(t.data.slice(0, 4))
      setRecentEvents(ev.data.slice(0, 6))
      window.dispatchEvent(new CustomEvent('portal:updated'))
    } catch { /* keep showing last good data on a transient failure */ }
    setLoading(false)
  }, [nvrOnly])

  useEffect(() => {
    load()
    const timer = setInterval(load, REFRESH_MS)
    window.addEventListener('portal:refresh', load)
    return () => { clearInterval(timer); window.removeEventListener('portal:refresh', load) }
  }, [load])

  if (loading) return (
    <div className="flex items-center justify-center h-64">
      <div className="animate-spin rounded-full h-10 w-10 border-2 border-brand-500 border-t-transparent" />
    </div>
  )

  if (nvrOnly) return (
    <div className="space-y-6 animate-fade-in">
      {nvrs.length > 0 ? <NVRCard nvrs={nvrs} /> : (
        <div className="card p-6 text-sm text-slate-500">No NVR data available.</div>
      )}
    </div>
  )

  const slaColor = stats?.sla_month >= 99.9 ? 'green' : stats?.sla_month >= 99 ? 'yellow' : 'red'
  const byType = Object.fromEntries((stats?.device_types || []).map(dt => [dt.device_type, dt]))

  return (
    <div className="space-y-6 animate-fade-in">
      {/* Stat cards */}
      <div className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-4">
        <TrendStatCard
          trendKey="total_hosts" title="Total Hosts" value={stats?.total_hosts ?? null} icon={Monitor} color="blue"
          onView={() => setViewDeviceType('all')}
          subtitle={[
            { text: `${stats?.hosts_up ?? 0} up`, className: 'text-emerald-600 font-medium' },
            { text: `${stats?.hosts_down ?? 0} down`, className: 'text-red-600 font-medium' },
            { text: `${stats?.host_status?.unreachable ?? 0} unknown`, className: 'text-amber-600 font-medium' },
          ]}
        />
        {TOP_CARDS.map(({ type, color }) => {
          const dt = byType[type]
          return (
            <TrendStatCard
              key={type}
              trendKey={`devtype:${type}`}
              title={type}
              value={dt?.total ?? 0}
              icon={DEVICE_ICONS[type] || Boxes}
              color={color}
              onView={() => setViewDeviceType(type)}
              subtitle={[
                { text: `${dt?.up ?? 0} up`, className: 'text-emerald-600 font-medium' },
                { text: `${dt?.down ?? 0} down`, className: 'text-red-600 font-medium' },
                { text: `${dt?.unknown ?? 0} unknown`, className: 'text-amber-600 font-medium' },
              ]}
            />
          )
        })}
        <TrendStatCard
          trendKey="sla_month" title="SLA This Month" value={stats?.sla_month ?? null}
          displayValue={stats?.sla_month != null ? `${stats.sla_month}%` : '—'}
          icon={TrendingUp} color="blue" subtitle="Target: 99.9%"
        />
      </div>

      {/* Infrastructure Overview + Host Status + Top Down Hosts */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        <div className="card p-6 xl:col-span-1">
          <h2 className="text-base font-semibold text-slate-800 mb-4">Infrastructure Overview <span className="text-slate-400 font-normal">(By Device Type)</span></h2>
          {(stats?.device_types || []).length === 0 ? (
            <p className="text-sm text-slate-400 py-8 text-center">No hosts discovered yet.</p>
          ) : (
            <>
              <div className="mb-4">
                <DeviceTypeDonut deviceTypes={stats.device_types} total={stats.total_hosts} />
              </div>
              <div className="table-container">
              <table className="table table-compact">
                <thead>
                  <tr><th>Device Type</th><th>Total</th><th>Up</th><th>Down</th><th>Unknown</th><th>Up %</th><th>Trend</th><th></th></tr>
                </thead>
                <tbody>
                  {stats.device_types.map(dt => (
                    <DeviceTypeRow key={dt.device_type} dt={dt} onView={() => setViewDeviceType(dt.device_type)} />
                  ))}
                  <tr className="font-semibold">
                    <td className="text-slate-800">Total</td>
                    <td className="font-mono">{stats.device_types.reduce((s, d) => s + d.total, 0)}</td>
                    <td className="font-mono text-emerald-600">{stats.device_types.reduce((s, d) => s + d.up, 0)}</td>
                    <td className="font-mono text-red-600">{stats.device_types.reduce((s, d) => s + d.down, 0)}</td>
                    <td className="font-mono text-slate-400">{stats.device_types.reduce((s, d) => s + d.unknown, 0)}</td>
                    <td className="font-mono text-slate-700">
                      {(() => {
                        const up = stats.device_types.reduce((s, d) => s + d.up, 0)
                        const down = stats.device_types.reduce((s, d) => s + d.down, 0)
                        return up + down ? `${Math.round((up / (up + down)) * 100)}%` : '—'
                      })()}
                    </td>
                    <td />
                    <td />
                  </tr>
                </tbody>
              </table>
              </div>
            </>
          )}
        </div>

        <div className="card p-6 xl:col-span-1">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-base font-semibold text-slate-800">Quick Host Status Overview</h2>
            <span className="text-xs text-slate-400">Total: {stats?.total_hosts ?? 0}</span>
          </div>
          <HostStatusDonut data={stats?.host_status} total={stats?.total_hosts} />
        </div>

        <div className="card p-6 xl:col-span-1">
          <h2 className="text-base font-semibold text-slate-800 mb-4">Top 5 Down Hosts</h2>
          {(stats?.top_down_hosts || []).length === 0 ? (
            <div className="text-center py-8">
              <CheckCircle className="w-10 h-10 text-emerald-500/60 mx-auto mb-2" />
              <p className="text-sm text-slate-500">No hosts currently down</p>
            </div>
          ) : (
            <ul className="space-y-2">
              {stats.top_down_hosts.map(h => (
                <li key={h.name} className="flex items-center gap-3 px-3 py-2.5 rounded-lg bg-red-50/60 border border-red-100">
                  <span className="w-2 h-2 rounded-full bg-red-500 shrink-0 pulse-dot red" />
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium text-slate-800 truncate">{h.name}</p>
                    <p className="text-xs text-slate-500 truncate flex items-center gap-1">
                      {h.ip && <><MapPin size={10} className="shrink-0" />{h.ip}</>}
                      {h.problem && <span className="truncate">{h.ip ? ` · ${h.problem}` : h.problem}</span>}
                    </p>
                  </div>
                  <span className="badge-gray shrink-0">{h.device_type}</span>
                  <span className="badge-red shrink-0">Down</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {/* Website / Application monitoring -- uptime, response time, and SSL
          cert status for public-facing sites monitored via Zabbix Web
          scenarios (e.g. sysnetglobal.com), shown separately from internal
          infrastructure since it's what the customer's own visitors see. */}
      {(stats?.websites || []).length > 0 && (
        <div className="card p-6">
          <h2 className="text-base font-semibold text-slate-800 mb-4">Website / Application Monitoring</h2>
          <ul className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {stats.websites.map(w => <WebsiteRow key={w.name} w={w} />)}
          </ul>
        </div>
      )}

      {/* ISP/WAN link monitoring -- the firewall uplinks the customer's actual
          internet circuits terminate on. Separate from "Website / Application
          Monitoring" above: that's outbound reachability of public sites,
          this is the inbound WAN circuit itself (link up/down, latency,
          packet loss, utilization) -- the thing that's down when "the
          internet is down" but every internal host still shows green. */}
      {((stats?.wan_links || []).length > 0 || (stats?.internet_checks || []).length > 0) && (
        <div className="card p-6">
          <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
            <h2 className="text-base font-semibold text-slate-800">ISP / WAN Link Monitoring</h2>
            <WANSummary links={stats.wan_links || []} />
          </div>
          {(stats.internet_checks || []).length > 0 && (
            <div className="flex flex-wrap items-center gap-2 mb-4">
              <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500">
                <Globe size={12} className="text-slate-400" />Internet reachability
              </span>
              {stats.internet_checks.map(c => <InternetCheckChip key={c.target} c={c} />)}
            </div>
          )}
          {(stats.wan_links || []).length > 0 && (
            <div className="table-container">
              <table className="table table-compact">
                <thead>
                  <tr>
                    <th>Link</th><th>Status</th><th>Download</th><th>Upload</th>
                    <th>Utilization</th><th>Errors / Discards <span className="font-normal normal-case">(pkt/s in/out)</span></th><th>Latency / Loss</th>
                  </tr>
                </thead>
                <tbody>
                  {stats.wan_links.map(l => <WANLinkRow key={l.link_name} l={l} />)}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* CCTV / NVR status -- per-NVR uptime, camera channels online/offline,
          recording/not recording and HDD health from the Hikvision ISAPI
          template. Click a row for the per-camera breakdown. */}
      {nvrs.length > 0 && <NVRCard nvrs={nvrs} />}

      {/* SLA Performance + Active Alerts + Tickets -- customer's top 3 concerns:
          "are you meeting the promise", "what's wrong right now", "how are my
          support requests doing" -- in that priority order. */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        <div className="card p-6">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-base font-semibold text-slate-800">SLA Performance (This Month)</h2>
            <Link to="/sla" className="text-xs font-medium text-brand-600 hover:text-brand-700">View Report</Link>
          </div>
          {stats?.sla_data_warning && (
            <p className="text-[11px] text-amber-600 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5 mb-3">
              {stats.sla_data_warning}
            </p>
          )}
          {(stats?.sla_performance || []).length === 0 ? (
            <p className="text-sm text-slate-400 py-8 text-center">No SLA data yet.</p>
          ) : (
            <>
              <div className="table-container">
                <table className="table table-compact">
                  <thead><tr><th>SLA Name</th><th>Target</th><th>Achieved</th><th>Status</th></tr></thead>
                  <tbody>
                    {stats.sla_performance.map(row => (
                      <tr key={row.name}>
                        <td className="font-medium text-slate-800">{row.name}</td>
                        <td className="font-mono">{row.target}%</td>
                        <td className="font-mono">{row.achieved}%</td>
                        <td>
                          <span className={
                            row.status === 'achieved' ? 'badge-green'
                            : row.status === 'at_risk' ? 'badge-yellow' : 'badge-red'
                          }>
                            {row.status === 'achieved' ? 'Achieved' : row.status === 'at_risk' ? 'At Risk' : 'Breached'}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="mt-4 pt-4 border-t border-surface-700">
                <div className="flex items-center justify-between text-xs mb-1.5">
                  <span className="font-medium text-slate-600">Overall SLA Achievement</span>
                  <span className="font-mono font-semibold text-slate-800">{stats.sla_month}%</span>
                </div>
                <div className="h-2 rounded-full bg-surface-700 overflow-hidden">
                  <div
                    className={`h-full rounded-full ${slaColor === 'green' ? 'bg-emerald-500' : slaColor === 'yellow' ? 'bg-amber-500' : 'bg-red-500'}`}
                    style={{ width: `${Math.min(stats.sla_month, 100)}%` }}
                  />
                </div>
              </div>
            </>
          )}
        </div>

        <div className="card p-6">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-base font-semibold text-slate-800">Active Alerts (From Zabbix)</h2>
            <Link to="/incidents" className="text-xs font-medium text-brand-600 hover:text-brand-700">View All</Link>
          </div>
          <div className="grid grid-cols-4 gap-2 mb-4">
            <SeverityMini label="Critical" value={stats?.alert_severity?.critical} color="text-red-600 bg-red-50 border-red-100" />
            <SeverityMini label="High" value={stats?.alert_severity?.high} color="text-orange-600 bg-orange-50 border-orange-100" />
            <SeverityMini label="Warning" value={stats?.alert_severity?.warning} color="text-amber-600 bg-amber-50 border-amber-100" />
            <SeverityMini label="Info" value={stats?.alert_severity?.info} color="text-blue-600 bg-blue-50 border-blue-100" />
          </div>
          {activeProblems.length === 0 ? (
            <p className="text-sm text-slate-400 py-4 text-center">No active problems</p>
          ) : (
            <ul className="space-y-2 max-h-56 overflow-y-auto">
              {activeProblems.map(p => (
                <li key={p.id} className="flex items-center justify-between gap-2 text-xs py-1.5 border-b border-surface-700 last:border-0">
                  <span className="text-slate-600 truncate">{fmtTime(p.started_at)} · {p.host}</span>
                  <span className={SEVERITY_COLORS[p.severity] || 'badge-gray'}>{p.severity}</span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="card p-6">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-base font-semibold text-slate-800">Tickets from GLPI</h2>
            <Link to="/tickets" className="text-xs font-medium text-brand-600 hover:text-brand-700">View All</Link>
          </div>
          <div className="grid grid-cols-4 gap-2 mb-4">
            <TicketMini label="Open" value={stats?.tickets_overview?.open} color="blue" />
            <TicketMini label="Pending" value={stats?.tickets_overview?.pending} color="yellow" />
            <TicketMini label="Resolved" value={stats?.tickets_overview?.resolved} color="green" />
            <TicketMini label="Overdue" value={stats?.tickets_overview?.overdue} color="red" />
          </div>
          {recentTickets.length === 0 ? (
            <p className="text-xs text-slate-400 text-center py-2">No recent tickets</p>
          ) : (
            <ul className="space-y-1.5">
              {recentTickets.map(t => (
                <li key={t.id} className="flex items-center justify-between gap-2 text-xs py-1.5 border-b border-surface-700 last:border-0">
                  <span className="text-slate-500 shrink-0">#{t.id}</span>
                  <span className="text-slate-700 truncate flex-1">{t.title}</span>
                  <span className={t.status === 'Closed' || t.status === 'Solved' ? 'badge-green' : 'badge-blue'}>{t.status}</span>
                </li>
              ))}
            </ul>
          )}
          <p className="text-xs text-slate-400 mt-3 text-center">All ticket data synced live from GLPI</p>
        </div>
      </div>

      {/* Recent Zabbix Events -- raw activity feed, secondary to the summarized
          Active Alerts panel above */}
      <div className="card p-6">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-base font-semibold text-slate-800">Recent Zabbix Events</h2>
          <Link to="/incidents" className="text-xs font-medium text-brand-600 hover:text-brand-700">View All</Link>
        </div>
        {recentEvents.length === 0 ? (
          <div className="text-center py-8">
            <CheckCircle className="w-10 h-10 text-emerald-500/60 mx-auto mb-2" />
            <p className="text-sm text-slate-500">No recent events</p>
          </div>
        ) : (
          <ul className="grid grid-cols-1 md:grid-cols-2 gap-2">
            {recentEvents.map(ev => (
              <li key={ev.id} className="flex items-center gap-3 px-3 py-2.5 rounded-lg bg-surface-700/40 border border-surface-600/40">
                <span className={`w-2 h-2 rounded-full shrink-0 ${ev.status === 'open' ? 'bg-red-500 pulse-dot red' : 'bg-emerald-500'}`} />
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-slate-800 truncate">{ev.host}</p>
                  <p className="text-xs text-slate-500 truncate" title={ev.problem}>{ev.problem}</p>
                </div>
                {ev.occurrences > 1 && <span className="badge-yellow shrink-0">×{ev.occurrences}</span>}
                <span className={SEVERITY_COLORS[ev.severity] || 'badge-gray'}>{ev.severity}</span>
                <span className="text-[11px] text-slate-400 shrink-0 w-14 text-right">{fmtTime(ev.started_at)}</span>
              </li>
            ))}
          </ul>
        )}
        <p className="text-xs text-slate-400 mt-3 text-center">Most recent distinct events from Zabbix (last 24h)</p>
      </div>

      {/* Resource Utilization */}
      <div className="card p-6">
        <h2 className="text-base font-semibold text-slate-800 mb-5">Resource Utilization (Overall)</h2>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-6 justify-items-center">
          {(stats?.resource_utilization || []).map(g => (
            <ResourceGauge key={g.label} label={g.label} value={g.value} unit={g.unit} icon={RESOURCE_ICONS[g.label]} />
          ))}
        </div>
      </div>

      {/* Application Overview -- health of OUR monitoring stack itself
          (Zabbix/GLPI/Grafana/VictoriaMetrics/Portal), not the customer's own
          infrastructure -- least customer-relevant section, kept last. */}
      <div className="card p-6">
        <h2 className="text-base font-semibold text-slate-800 mb-4">Application Overview</h2>
        <div className="table-container">
          <table className="table">
            <thead><tr><th>Application</th><th>Status</th><th>Response Time</th></tr></thead>
            <tbody>
              {(stats?.app_overview || []).map(app => (
                <tr key={app.name}>
                  <td className="font-medium text-slate-800">{app.name}</td>
                  <td>
                    <span className={`inline-flex items-center gap-1.5 ${app.status === 'up' ? 'text-emerald-600' : 'text-red-600'} text-sm font-medium`}>
                      <span className={`w-1.5 h-1.5 rounded-full ${app.status === 'up' ? 'bg-emerald-500' : 'bg-red-500'}`} />
                      {app.status === 'up' ? 'Up' : 'Down'}
                    </span>
                  </td>
                  <td className="font-mono text-slate-500">{app.response_ms} ms</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Last incident notice */}
      {stats?.last_incident && (
        <div className="flex items-center gap-3 px-5 py-4 rounded-xl bg-amber-50 border border-amber-200">
          <Clock size={16} className="text-amber-600 shrink-0" />
          <div>
            <p className="text-sm font-medium text-amber-800">Last Recorded Incident</p>
            <p className="text-xs text-amber-700/80 mt-0.5">{stats.last_incident}</p>
          </div>
        </div>
      )}

      {viewDeviceType && (
        <HostListModal deviceType={viewDeviceType} onClose={() => setViewDeviceType(null)} />
      )}
    </div>
  )
}

// Wraps StatCard with a real, session-observed trend line (see lib/history.js)
// -- a separate component (not inline in a .map) so the useHistory hook
// always runs in its own instance, never inside a parent's render loop.
function TrendStatCard({ trendKey, value, displayValue, ...rest }) {
  const series = useHistory(trendKey, value)
  const color = statCardColor(rest.color)
  return (
    <StatCard
      {...rest}
      value={displayValue ?? value ?? '—'}
      sparkline={<div className="mt-2 -mx-1"><Sparkline data={series} color={color} /></div>}
    />
  )
}

function DeviceTypeRow({ dt, onView }) {
  const series = useHistory(`devtype-uppct:${dt.device_type}`, dt.up_pct)
  const trendColor = dt.up_pct >= 99 ? '#10b981' : dt.up_pct >= 90 ? '#f59e0b' : '#ef4444'
  return (
    <tr>
      <td className="font-medium text-slate-800">{dt.device_type}</td>
      <td className="font-mono">{dt.total}</td>
      <td className="font-mono text-emerald-600">{dt.up}</td>
      <td className="font-mono text-red-600">{dt.down}</td>
      <td className="font-mono text-slate-400">{dt.unknown}</td>
      <td className={`font-mono font-medium ${dt.up_pct >= 99 ? 'text-emerald-600' : dt.up_pct >= 90 ? 'text-amber-600' : 'text-red-600'}`}>
        {dt.up_pct}%
      </td>
      <td className="w-16"><Sparkline data={series} color={trendColor} height={20} /></td>
      <td className="text-right">
        <button onClick={onView} className="text-xs font-medium text-brand-600 hover:text-brand-700">View</button>
      </td>
    </tr>
  )
}

function TicketMini({ label, value, color }) {
  const colors = {
    blue: 'text-brand-600 bg-brand-50 border-brand-100',
    yellow: 'text-amber-600 bg-amber-50 border-amber-100',
    green: 'text-emerald-600 bg-emerald-50 border-emerald-100',
    red: 'text-red-600 bg-red-50 border-red-100',
  }
  return (
    <div className={`rounded-xl border px-2 py-2.5 text-center ${colors[color]}`}>
      <p className="text-xl font-bold font-mono">{value ?? 0}</p>
      <p className="text-[10px] font-medium opacity-80">{label}</p>
    </div>
  )
}

const CERT_STYLES = {
  valid: 'text-emerald-600 bg-emerald-50 border-emerald-100',
  expiring_soon: 'text-amber-600 bg-amber-50 border-amber-100',
  expired: 'text-red-600 bg-red-50 border-red-100',
  unknown: 'text-slate-400 bg-slate-50 border-slate-100',
}

function WebsiteRow({ w }) {
  const isUp = w.status === 'up'
  const isDown = w.status === 'down'
  return (
    <li className={`flex items-center gap-3 px-3 py-2.5 rounded-lg border ${isDown ? 'bg-red-50/60 border-red-100' : 'bg-surface-700/40 border-surface-600/40'}`}>
      <Globe size={16} className={`shrink-0 ${isUp ? 'text-emerald-500' : isDown ? 'text-red-500' : 'text-slate-400'}`} />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium text-slate-800 truncate">{w.name}</p>
        <p className="text-xs text-slate-500 truncate">
          {w.response_code != null ? `HTTP ${w.response_code}` : 'No response data'}
          {w.response_ms != null && ` · ${w.response_ms} ms`}
        </p>
      </div>
      <span className={isUp ? 'badge-green shrink-0' : isDown ? 'badge-red shrink-0' : 'badge-gray shrink-0'}>
        {isUp ? 'Up' : isDown ? 'Down' : 'Unknown'}
      </span>
      <span className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium shrink-0 ${CERT_STYLES[w.cert_status] || CERT_STYLES.unknown}`}>
        <Lock size={10} />
        {w.cert_status === 'unknown' || w.cert_days_left == null
          ? 'SSL: N/A'
          : w.cert_status === 'expired' ? 'SSL Expired'
          : `SSL: ${w.cert_days_left}d left`}
      </span>
    </li>
  )
}

const WAN_STATUS_BADGE = {
  up: 'badge-green', down: 'badge-red', no_traffic: 'badge-yellow', unknown: 'badge-gray',
}
const WAN_STATUS_LABEL = {
  up: 'Up', down: 'Down', no_traffic: 'No Traffic', unknown: 'Unknown',
}

function WANSummary({ links }) {
  const count = status => links.filter(l => l.status === status).length
  const highUtil = links.filter(l => l.high_utilization).length
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs">
      <span className="badge-green">{count('up')} Up</span>
      {count('down') > 0 && <span className="badge-red">{count('down')} Down</span>}
      {count('no_traffic') > 0 && <span className="badge-yellow">{count('no_traffic')} No Traffic</span>}
      {highUtil > 0 && <span className="badge-yellow">{highUtil} High Utilization</span>}
      {count('unknown') > 0 && <span className="badge-gray">{count('unknown')} Unknown</span>}
    </div>
  )
}

function InternetCheckChip({ c }) {
  const cls = c.status === 'up' ? 'badge-green' : c.status === 'down' ? 'badge-red' : 'badge-gray'
  return (
    <span className={cls}>
      {c.target}
      <span className="font-mono">
        {c.status === 'down' ? 'unreachable' : c.latency_ms != null ? `${c.latency_ms} ms` : '—'}
      </span>
    </span>
  )
}

function fmtMbps(v) {
  if (v == null) return '—'
  return v >= 100 ? `${Math.round(v)} Mbps` : `${v} Mbps`
}

function fmtRate(v) {
  if (v == null) return '—'
  return v >= 10 ? Math.round(v) : Math.round(v * 10) / 10
}

function TrafficCell({ value, trend, icon: Icon, color }) {
  return (
    <td className="min-w-[110px]">
      <div className="flex items-center gap-1 font-mono text-slate-700">
        <Icon size={11} style={{ color }} />{fmtMbps(value)}
      </div>
      <Sparkline data={trend} color={color} height={20} />
    </td>
  )
}

function UtilizationCell({ l }) {
  if (l.utilization_pct == null) {
    return <td className="text-slate-400 text-[11px]">Set ISP bandwidth</td>
  }
  const pct = l.utilization_pct
  const bar = l.high_utilization ? 'bg-red-500' : pct >= 60 ? 'bg-amber-500' : 'bg-emerald-500'
  return (
    <td className="min-w-[120px]">
      <div className="flex items-center gap-2">
        <div className="h-1.5 flex-1 rounded-full bg-slate-200 overflow-hidden">
          <div className={`h-full rounded-full ${bar}`} style={{ width: `${Math.min(pct, 100)}%` }} />
        </div>
        <span className={`font-mono ${l.high_utilization ? 'text-red-600 font-medium' : 'text-slate-700'}`}>{pct}%</span>
      </div>
      <p className="text-[10px] text-slate-400 mt-0.5">
        of {fmtMbps(l.capacity_mbps)} {l.capacity_source === 'port' ? 'port speed' : 'plan'}
      </p>
    </td>
  )
}

function ErrorsCell({ l }) {
  const errors = (l.errors_in ?? 0) + (l.errors_out ?? 0)
  const discards = (l.discards_in ?? 0) + (l.discards_out ?? 0)
  const known = l.errors_in != null || l.discards_in != null
  if (!known) return <td className="text-slate-400">—</td>
  return (
    <td className="font-mono text-[11px] leading-5">
      <div className={errors > 0 ? 'text-red-600 font-medium' : 'text-slate-600'}>
        Err {fmtRate(l.errors_in)} / {fmtRate(l.errors_out)}
      </div>
      <div className={discards > 0 ? 'text-amber-600 font-medium' : 'text-slate-600'}>
        Disc {fmtRate(l.discards_in)} / {fmtRate(l.discards_out)}
      </div>
    </td>
  )
}

function WANLinkRow({ l }) {
  const lossHigh = l.packet_loss_pct != null && l.packet_loss_pct >= 5
  return (
    <tr>
      <td>
        <p className="font-medium text-slate-800">{l.link_name}</p>
        <p className="inline-flex items-center gap-1 text-[11px] text-slate-400"><MapPin size={10} />{l.site}</p>
      </td>
      <td>
        <span className={WAN_STATUS_BADGE[l.status] || 'badge-gray'}>
          {WAN_STATUS_LABEL[l.status] || 'Unknown'}
        </span>
      </td>
      <TrafficCell value={l.bandwidth_in_mbps} trend={l.trend_in_mbps} icon={ArrowDown} color="#2563eb" />
      <TrafficCell value={l.bandwidth_out_mbps} trend={l.trend_out_mbps} icon={ArrowUp} color="#7c3aed" />
      <UtilizationCell l={l} />
      <ErrorsCell l={l} />
      <td className="font-mono text-[11px] leading-5">
        <div className="text-slate-600">{l.latency_ms != null ? `${l.latency_ms} ms` : '—'}</div>
        <div className={lossHigh ? 'text-red-600 font-medium' : 'text-slate-600'}>
          {l.packet_loss_pct != null ? `${l.packet_loss_pct}% loss` : '—'}
        </div>
      </td>
    </tr>
  )
}

function SeverityMini({ label, value, color }) {
  return (
    <div className={`rounded-lg border px-2 py-2 text-center ${color}`}>
      <p className="text-lg font-bold font-mono">{value ?? 0}</p>
      <p className="text-[10px] font-medium">{label}</p>
    </div>
  )
}

function fmtUptime(sec) {
  if (sec == null) return '—'
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600)
  if (d > 0) return `${d}d ${h}h`
  const m = Math.floor((sec % 3600) / 60)
  return `${h}h ${m}m`
}

function NVRSummary({ rows }) {
  const ok = rows.filter(r => r.state === 'ok')
  const issues = ok.filter(r => r.channels_online < r.channels_total || r.recording_active < r.recording_total
    || r.hdd.some(x => x !== 'ok')).length
  const noData = rows.length - ok.length
  const camsOffline = ok.reduce((n, r) => n + r.channels_total - r.channels_online, 0)
  const camsNotRec = ok.reduce((n, r) => n + r.recording_total - r.recording_active, 0)
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs">
      <span className="badge-green">{ok.length - issues} Healthy</span>
      {issues > 0 && <span className="badge-yellow">{issues} Need attention</span>}
      {noData > 0 && <span className="badge-gray">{noData} No data</span>}
      {camsOffline > 0 && <span className="badge-red">{camsOffline} Cameras offline</span>}
      {camsNotRec > 0 && <span className="badge-red">{camsNotRec} Not recording</span>}
    </div>
  )
}

function CountCell({ value, total }) {
  if (!total) return <span className="text-slate-400">—</span>
  const cls = value === total ? 'badge-green' : value === 0 ? 'badge-red' : 'badge-yellow'
  return <span className={cls}>{value}/{total}</span>
}

function MissingCell({ value, total }) {
  if (!total) return <span className="text-slate-400">—</span>
  return <span className={value === 0 ? 'badge-green' : 'badge-red'}>{value}</span>
}

function CameraBadge({ value, yes, no }) {
  if (value == null) return <span className="badge-gray">No data</span>
  return <span className={value ? 'badge-green' : 'badge-red'}>{value ? yes : no}</span>
}

function NVRRow({ n }) {
  const [open, setOpen] = useState(false)
  if (n.state !== 'ok') {
    const label = n.state === 'auth_failed' ? 'Login failed' : n.ping ? 'Port closed' : 'Unreachable'
    return (
      <tr>
        <td className="font-medium text-slate-800">{n.name}</td>
        <td colSpan={6}><span className={n.state === 'auth_failed' ? 'badge-yellow' : 'badge-red'} title={n.error || ''}>{label}</span></td>
      </tr>
    )
  }
  const cameras = n.cameras || []
  // Problem cameras first so they're visible without scrolling the list
  const sorted = [...cameras].sort((a, b) =>
    (a.online === false || a.recording === false ? 0 : 1) - (b.online === false || b.recording === false ? 0 : 1))
  return (
    <>
      <tr className={cameras.length ? 'cursor-pointer hover:bg-slate-50' : ''} onClick={() => cameras.length && setOpen(o => !o)}>
        <td className="font-medium text-slate-800">
          <span className="inline-flex items-center gap-1">
            {cameras.length > 0 && (open ? <ChevronDown size={14} className="text-slate-400" /> : <ChevronRight size={14} className="text-slate-400" />)}
            {n.name}
          </span>
        </td>
        <td>{fmtUptime(n.uptime_seconds)}</td>
        <td><CountCell value={n.channels_online} total={n.channels_total} /></td>
        <td><MissingCell value={n.channels_total - n.channels_online} total={n.channels_total} /></td>
        <td><CountCell value={n.recording_active} total={n.recording_total} /></td>
        <td><MissingCell value={n.recording_total - n.recording_active} total={n.recording_total} /></td>
        <td>
          {n.hdd.length === 0 ? <span className="text-slate-400">—</span> : (
            <div className="flex flex-wrap gap-1">
              {n.hdd.map((x, i) => <span key={i} className={x === 'ok' ? 'badge-green' : 'badge-red'}>{x === 'ok' ? 'OK' : x}</span>)}
            </div>
          )}
        </td>
      </tr>
      {open && (
        <tr>
          <td colSpan={7} className="bg-slate-50">
            <table className="table table-compact">
              <thead>
                <tr><th>Ch</th><th>Camera</th><th>Status</th><th>Recording</th></tr>
              </thead>
              <tbody>
                {sorted.map(c => (
                  <tr key={c.channel}>
                    <td className="text-slate-500">{c.channel}</td>
                    <td className="text-slate-800">{c.name}</td>
                    <td><CameraBadge value={c.online} yes="Online" no="Offline" /></td>
                    <td><CameraBadge value={c.recording} yes="Recording" no="Not recording" /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </td>
        </tr>
      )}
    </>
  )
}

function NVRCard({ nvrs }) {
  return (
    <div className="card p-6">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <h2 className="inline-flex items-center gap-2 text-base font-semibold text-slate-800">
          <Video size={16} className="text-slate-400" />CCTV / NVR Status
        </h2>
        <div className="flex flex-wrap items-center gap-3">
          <NVRSummary rows={nvrs} />
          <NVRDownloadButton kind="pdf" />
          <NVRDownloadButton kind="csv" />
        </div>
      </div>
      <div className="table-container">
        <table className="table table-compact">
          <thead>
            <tr><th>NVR</th><th>Uptime</th><th>Online</th><th>Offline</th><th>Recording</th><th>Not Recording</th><th>HDD</th></tr>
          </thead>
          <tbody>
            {nvrs.map(n => <NVRRow key={n.name} n={n} />)}
          </tbody>
        </table>
      </div>
    </div>
  )
}

const NVR_DOWNLOADS = {
  pdf: { fetch: () => dashboardApi.nvrPdf(), type: 'application/pdf', label: 'PDF' },
  csv: { fetch: () => dashboardApi.nvrCsv(), type: 'text/csv', label: 'CSV' },
}

function NVRDownloadButton({ kind }) {
  const [busy, setBusy] = useState(false)
  const dl = NVR_DOWNLOADS[kind]
  const download = async () => {
    setBusy(true)
    try {
      const resp = await dl.fetch()
      const url = URL.createObjectURL(new Blob([resp.data], { type: dl.type }))
      const a = document.createElement('a')
      a.href = url
      a.download = `nvr_status_${format(new Date(), 'yyyy-MM-dd_HHmm')}.${kind}`
      a.click()
      URL.revokeObjectURL(url)
    } catch { /* leave the table as-is; user can retry */ }
    setBusy(false)
  }
  return (
    <button onClick={download} disabled={busy}
      className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50">
      <Download size={12} />{busy ? 'Generating…' : dl.label}
    </button>
  )
}
