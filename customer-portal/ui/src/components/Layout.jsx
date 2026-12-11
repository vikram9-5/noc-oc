import { severityDot } from '../lib/severity'
import { useEffect, useRef, useState } from 'react'
import { NavLink, Outlet, useNavigate } from 'react-router-dom'
import {
  LayoutDashboard, AlertTriangle, Ticket, Activity,
  BarChart3, FileText, Settings, LogOut, Radar, Menu, Bell, ChevronDown, RefreshCw, Calendar, CheckCircle2, Bot, BookOpen,
  Server, LineChart, LifeBuoy, ExternalLink, Copy, ShieldCheck, MonitorSmartphone, Wrench,
  Moon, Sun, Maximize2, Minimize2,
} from 'lucide-react'
import toast from 'react-hot-toast'
import sysnetLogo from '../assets/sysnet-logo-small.png'
import sysnetIcon from '../assets/sysnet-icon.png'
import { format, parseISO } from 'date-fns'
import { incidentsApi } from '../api/client'


function fmtNotifTime(s) {
  if (!s) return ''
  try { return format(parseISO(s.replace(' ', 'T')), 'h:mm a') } catch { return s }
}

const NOTIF_REFRESH_MS = 60000

const mainNavItems = [
  { to: '/',           icon: LayoutDashboard, label: 'Dashboard',  end: true },
  { to: '/incidents',  icon: AlertTriangle,   label: 'Incidents' },
  { to: '/root-cause', icon: Activity,        label: 'Root Cause' },
  { to: '/tickets',    icon: Ticket,          label: 'Tickets (GLPI)' },
  { to: '/metrics',    icon: BarChart3,       label: 'Metrics' },
  { to: '/sla',        icon: BarChart3,       label: 'SLA Report' },
  { to: '/reports',    icon: FileText,        label: 'Reports' },
  { to: '/sop',        icon: BookOpen,        label: 'SOP' },
  { to: '/assistant',  icon: Bot,             label: 'AI Assistant' },
]

// Full URLs on the host's private IP (SERVER_IP in .env) so admins can copy
// them. These admin UIs are restricted to ADMIN_ALLOW_CIDRS in nginx, so only
// admins see them.
const TOOLS_BASE = 'https://10.20.31.32'
const toolLinks = [
  { href: `${TOOLS_BASE}/zabbix/`,  icon: Server,    label: 'Zabbix' },
  { href: `${TOOLS_BASE}/grafana/`, icon: LineChart, label: 'Grafana' },
  { href: `${TOOLS_BASE}/glpi/`,    icon: LifeBuoy,  label: 'GLPI' },
]

function copyText(text) {
  const done = () => toast.success('URL copied')
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text).then(done).catch(() => toast.error('Copy failed'))
  }
  const ta = document.createElement('textarea')
  ta.value = text
  document.body.appendChild(ta)
  ta.select()
  try { document.execCommand('copy'); done() } catch { toast.error('Copy failed') }
  document.body.removeChild(ta)
}

export default function Layout() {
  const navigate = useNavigate()
  const user = JSON.parse(localStorage.getItem('user') || '{}')
  const nvrOnly = !user.is_admin && !!user.tenant?.nvr_only
  const navItems = nvrOnly ? mainNavItems.filter(i => i.to === '/' || i.to === '/assistant') : mainNavItems

  const [collapsed, setCollapsed] = useState(false)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [isMobile, setIsMobile] = useState(() => window.matchMedia('(max-width: 767px)').matches)
  useEffect(() => {
    const mq = window.matchMedia('(max-width: 767px)')
    const on = (e) => { setIsMobile(e.matches); if (!e.matches) setMobileOpen(false) }
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  const mini = collapsed && !isMobile
  const [menuOpen, setMenuOpen] = useState(false)
  const [notifOpen, setNotifOpen] = useState(false)
  const [now, setNow] = useState(new Date())
  const [lastUpdated, setLastUpdated] = useState(null)
  const [fetchError, setFetchError] = useState(false)
  // Theme + NOC wall mode (persisted per browser). ?wall=1 opens straight into wall mode for TV screens.
  const [dark, setDark] = useState(() => localStorage.getItem('portal:theme') === 'dark')
  const [wall, setWall] = useState(() => new URLSearchParams(window.location.search).get('wall') === '1' || localStorage.getItem('portal:wall') === '1')
  useEffect(() => {
    document.documentElement.classList.toggle('theme-dark', dark)
    localStorage.setItem('portal:theme', dark ? 'dark' : 'light')
  }, [dark])
  useEffect(() => {
    document.documentElement.classList.toggle('wall', wall)
    localStorage.setItem('portal:wall', wall ? '1' : '0')
    if (!wall && document.fullscreenElement) document.exitFullscreen?.().catch(() => {})
  }, [wall])
  const toggleWall = () => {
    const next = !wall
    setWall(next)
    if (next) document.documentElement.requestFullscreen?.().catch(() => {})
  }
  const [problems, setProblems] = useState([])
  const menuRef = useRef(null)
  const notifRef = useRef(null)

  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 1000)
    return () => clearInterval(t)
  }, [])

  useEffect(() => {
    const onClick = (e) => {
      if (menuRef.current && !menuRef.current.contains(e.target)) setMenuOpen(false)
      if (notifRef.current && !notifRef.current.contains(e.target)) setNotifOpen(false)
    }
    document.addEventListener('mousedown', onClick)
    return () => document.removeEventListener('mousedown', onClick)
  }, [])

  // "Last updated" reflects whenever any page actually finished a live data
  // fetch (pages dispatch this after their own load() resolves), not a
  // fixed timer -- so it's honest about when data last actually changed.
  useEffect(() => {
    const onUpdated = () => { setLastUpdated(new Date()); setFetchError(false) }
    const onError = () => setFetchError(true)
    window.addEventListener('portal:updated', onUpdated)
    window.addEventListener('portal:error', onError)
    return () => { window.removeEventListener('portal:updated', onUpdated); window.removeEventListener('portal:error', onError) }
  }, [])

  // Real active problems for the notification bell -- polled independently
  // of whatever page is currently open, so the badge/dropdown are accurate
  // even when sitting on e.g. the Reports page.
  useEffect(() => {
    if (nvrOnly) return
    let cancelled = false
    const load = () => incidentsApi.active()
      .then(r => { if (!cancelled) { setProblems(r.data); window.dispatchEvent(new CustomEvent('portal:updated')) } })
      .catch(() => { if (!cancelled) window.dispatchEvent(new CustomEvent('portal:error')) })
    load()
    const t = setInterval(load, NOTIF_REFRESH_MS)
    window.addEventListener('portal:refresh', load)
    return () => { cancelled = true; clearInterval(t); window.removeEventListener('portal:refresh', load) }
  }, [])

  const problemCount = problems.length

  const logout = () => {
    localStorage.removeItem('token')
    localStorage.removeItem('user')
    navigate('/login')
  }

  return (
    <div className="flex h-screen overflow-hidden bg-surface-900">
      {/* ── Sidebar (dark) ── */}
      {mobileOpen && <div className="fixed inset-0 bg-black/50 z-30 md:hidden" onClick={() => setMobileOpen(false)} />}
      <aside className={`${mini ? 'md:w-[76px]' : 'md:w-64'} w-64 fixed md:static inset-y-0 left-0 z-40 ${mobileOpen ? 'translate-x-0' : '-translate-x-full'} md:translate-x-0 flex flex-col bg-ink-950 shrink-0 transition-all duration-200 ${wall ? '!hidden' : ''}`}>
        {/* Logo */}
        <div className="flex items-center gap-3 px-5 py-5 border-b border-ink-700">
          {mini ? (
            <img src={sysnetIcon} alt="Sysnet" className="w-9 h-9 rounded-xl bg-white p-0.5 shrink-0" />
          ) : (
            <img src={sysnetLogo} alt="Sysnet Technology Navigator" className="h-11 w-auto shrink-0" />
          )}
          {!mini && (
            <div className="min-w-0">
              <p className="text-sm font-bold text-white leading-tight truncate">Monitoring Portal</p>
              <p className="text-[11px] text-ink-400 truncate">Infrastructure Reporting</p>
            </div>
          )}
        </div>

        {/* Nav */}
        <nav className="flex-1 px-3 py-4 space-y-1 overflow-y-auto" onClick={(e) => { if (e.target.closest('a')) setMobileOpen(false) }}>
          {!mini && <p className="px-3 pb-1 text-[11px] font-semibold text-ink-400 uppercase tracking-wider">Main</p>}
          {navItems.map(({ to, icon: Icon, label, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              title={mini ? label : undefined}
              className={({ isActive }) =>
                `flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm font-medium transition-all duration-150 ${
                  isActive
                    ? 'bg-brand-500 text-white shadow-md shadow-brand-500/30'
                    : 'text-ink-200 hover:text-white hover:bg-ink-700'
                }`
              }
            >
              <Icon size={18} className="shrink-0" />
              {!mini && <span className="flex-1 truncate">{label}</span>}
            </NavLink>
          ))}

          {user.is_admin && (
            <>
              {!mini && <p className="px-3 pt-4 pb-1 text-[11px] font-semibold text-ink-400 uppercase tracking-wider">Admin</p>}
              <NavLink
                to="/admin"
                title={mini ? 'Admin Panel' : undefined}
                className={({ isActive }) =>
                  `flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm font-medium transition-all duration-150 ${
                    isActive ? 'bg-brand-500 text-white shadow-md shadow-brand-500/30' : 'text-ink-200 hover:text-white hover:bg-ink-700'
                  }`
                }
              >
                <Settings size={18} className="shrink-0" />
                {!mini && <span className="flex-1 truncate">Settings</span>}
              </NavLink>
              <NavLink
                to="/wazuh"
                title={mini ? 'Wazuh SIEM' : undefined}
                className={({ isActive }) =>
                  `flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm font-medium transition-all duration-150 ${
                    isActive ? 'bg-brand-500 text-white shadow-md shadow-brand-500/30' : 'text-ink-200 hover:text-white hover:bg-ink-700'
                  }`
                }
              >
                <ShieldCheck size={18} className="shrink-0" />
                {!mini && <span className="flex-1 truncate">Wazuh SIEM</span>}
              </NavLink>
              <NavLink
                to="/remote-desktop"
                title={mini ? 'Remote Desktop' : undefined}
                className={({ isActive }) =>
                  `flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm font-medium transition-all duration-150 ${
                    isActive ? 'bg-brand-500 text-white shadow-md shadow-brand-500/30' : 'text-ink-200 hover:text-white hover:bg-ink-700'
                  }`
                }
              >
                <MonitorSmartphone size={18} className="shrink-0" />
                {!mini && <span className="flex-1 truncate">Remote Desktop</span>}
              </NavLink>
              <NavLink
                to="/patch"
                title={mini ? 'Patch & Scripts' : undefined}
                className={({ isActive }) =>
                  `flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm font-medium transition-all duration-150 ${
                    isActive ? 'bg-brand-500 text-white shadow-md shadow-brand-500/30' : 'text-ink-200 hover:text-white hover:bg-ink-700'
                  }`
                }
              >
                <Wrench size={18} className="shrink-0" />
                {!mini && <span className="flex-1 truncate">Patch &amp; Scripts</span>}
              </NavLink>

              {!mini && <p className="px-3 pt-4 pb-1 text-[11px] font-semibold text-ink-400 uppercase tracking-wider">Tools</p>}
              {toolLinks.map(({ href, icon: Icon, label }) => mini ? (
                <a
                  key={href}
                  href={href}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={href}
                  className="flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm font-medium transition-all duration-150 text-ink-200 hover:text-white hover:bg-ink-700"
                >
                  <Icon size={18} className="shrink-0" />
                </a>
              ) : (
                <div key={href} className="px-3 py-2 rounded-xl hover:bg-ink-700 transition-all duration-150">
                  <a
                    href={href}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="flex items-center gap-3 text-sm font-medium text-ink-200 hover:text-white"
                  >
                    <Icon size={18} className="shrink-0" />
                    <span className="flex-1 truncate">{label}</span>
                    <ExternalLink size={13} className="shrink-0 text-ink-400" />
                  </a>
                  <div className="flex items-center gap-1.5 mt-1 pl-[30px]">
                    <span className="flex-1 min-w-0 truncate text-[11px] text-ink-400 select-all" title={href}>{href}</span>
                    <button
                      onClick={() => copyText(href)}
                      className="p-1 rounded text-ink-400 hover:text-white hover:bg-ink-950 transition-colors shrink-0"
                      title={`Copy ${label} URL`}
                    >
                      <Copy size={12} />
                    </button>
                  </div>
                </div>
              ))}
            </>
          )}
        </nav>

        {/* User */}
        <div className="px-3 py-4 border-t border-ink-700">
          <div className="flex items-center gap-3 px-2 py-2 rounded-xl">
            <div className="w-8 h-8 rounded-full bg-gradient-to-br from-brand-400 to-brand-600 flex items-center justify-center text-white text-xs font-bold shrink-0">
              {(user.full_name || user.email || 'U')[0].toUpperCase()}
            </div>
            {!mini && (
              <>
                <div className="flex-1 min-w-0">
                  <p className="text-xs font-medium text-white truncate">{user.full_name || 'User'}</p>
                  <p className="text-[11px] text-ink-400 truncate">{user.email}</p>
                </div>
                <button onClick={logout} className="text-ink-400 hover:text-red-400 transition-colors shrink-0" title="Logout">
                  <LogOut size={15} />
                </button>
              </>
            )}
          </div>
        </div>
      </aside>

      {/* ── Main ── */}
      <main className="flex-1 min-w-0 flex flex-col overflow-hidden">
        {/* Top bar */}
        <header className="flex items-center justify-between gap-2 md:gap-4 px-3 md:px-6 py-3 md:py-3.5 bg-surface-800 border-b border-surface-600 shrink-0">
          <div className="flex items-center gap-2 md:gap-4 min-w-0">
            <button
              onClick={() => isMobile ? setMobileOpen(o => !o) : setCollapsed(c => !c)}
              className="p-2 rounded-lg text-slate-500 hover:text-slate-800 hover:bg-surface-700 transition-colors shrink-0"
              title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            >
              <Menu size={18} />
            </button>
            <div className="min-w-0">
              <h1 className="text-sm md:text-base font-bold text-blue-600 truncate">
                SysNet Global Technology Pvt. Ltd.
              </h1>
              <p className="hidden sm:block text-xs text-slate-500 truncate italic font-bold">
                "Monitor Today, Prevent Tomorrow. Keep Business Running."
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1 md:gap-3 shrink-0">
            <div className="hidden md:flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface-700 border border-surface-600 text-xs text-slate-600 font-medium">
              <Calendar size={13} className="text-slate-400" />
              {format(now, 'MMM d, yyyy')}
            </div>

            {lastUpdated && (
              <span className="hidden xl:inline text-xs text-slate-400">
                Last Updated: {format(lastUpdated, 'h:mm:ss a')}
              </span>
            )}

            <LiveStatus now={now} lastUpdated={lastUpdated} error={fetchError} />

            <button
              onClick={() => setDark(d => !d)}
              className="p-2 rounded-lg text-slate-500 hover:text-slate-800 hover:bg-surface-700 transition-colors"
              title={dark ? 'Light mode' : 'Dark mode'} aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'}
            >
              {dark ? <Sun size={16} /> : <Moon size={16} />}
            </button>

            <button
              onClick={toggleWall}
              className="hidden md:inline-flex p-2 rounded-lg text-slate-500 hover:text-slate-800 hover:bg-surface-700 transition-colors"
              title={wall ? 'Exit wall / TV mode' : 'Wall / TV mode (full screen, larger text, no sidebar)'}
              aria-label={wall ? 'Exit wall mode' : 'Enter wall mode'}
            >
              {wall ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
            </button>

            <button
              onClick={() => window.dispatchEvent(new CustomEvent('portal:refresh'))}
              className="p-2 rounded-lg text-slate-500 hover:text-slate-800 hover:bg-surface-700 transition-colors"
              title="Refresh now"
            >
              <RefreshCw size={16} />
            </button>

            {!nvrOnly && (<div className="relative" ref={notifRef}>
              <button
                onClick={() => setNotifOpen(o => !o)}
                className="relative p-2 rounded-lg text-slate-500 hover:text-slate-800 hover:bg-surface-700 transition-colors"
                title={problemCount ? `${problemCount} active problem${problemCount === 1 ? '' : 's'}` : 'No active problems'}
              >
                <Bell size={16} />
                {!!problemCount && (
                  <span className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 px-1 rounded-full bg-red-500 text-white text-[10px] font-bold flex items-center justify-center leading-none">
                    {problemCount > 99 ? '99+' : problemCount}
                  </span>
                )}
              </button>
              {notifOpen && (
                <div className="absolute right-0 mt-2 w-[calc(100vw-1.5rem)] max-w-xs sm:w-80 card p-0 shadow-lg z-20 animate-fade-in overflow-hidden">
                  <div className="px-4 py-3 border-b border-surface-700 flex items-center justify-between">
                    <p className="text-sm font-semibold text-slate-800">Notifications</p>
                    <span className="text-xs text-slate-400">{problemCount} active</span>
                  </div>
                  {problems.length === 0 ? (
                    <div className="py-8 text-center">
                      <CheckCircle2 className="w-8 h-8 text-emerald-500/60 mx-auto mb-2" />
                      <p className="text-sm text-slate-500">No active problems</p>
                    </div>
                  ) : (
                    <ul className="max-h-80 overflow-y-auto divide-y divide-surface-700">
                      {problems.slice(0, 8).map(p => (
                        <li key={p.id} className="flex items-start gap-2.5 px-4 py-2.5">
                          <span className={`w-2 h-2 rounded-full mt-1.5 shrink-0 ${severityDot(p.severity)}`} />
                          <div className="min-w-0 flex-1">
                            <p className="text-xs font-medium text-slate-800 truncate">{p.host}</p>
                            <p className="text-xs text-slate-500 truncate" title={p.problem}>{p.problem}</p>
                          </div>
                          <span className="text-[11px] text-slate-400 shrink-0">{fmtNotifTime(p.started_at)}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                  <NavLink
                    to="/incidents"
                    onClick={() => setNotifOpen(false)}
                    className="block text-center py-2.5 text-xs font-medium text-brand-600 hover:bg-surface-700 border-t border-surface-700 transition-colors"
                  >
                    View All Incidents
                  </NavLink>
                </div>
              )}
            </div>)}

            <div className="relative" ref={menuRef}>
              <button
                onClick={() => setMenuOpen(o => !o)}
                className="flex items-center gap-1.5 pl-1 pr-2 py-1 rounded-lg hover:bg-surface-700 transition-colors"
              >
                <div className="w-7 h-7 rounded-full bg-gradient-to-br from-brand-400 to-brand-600 flex items-center justify-center text-white text-xs font-bold">
                  {(user.full_name || user.email || 'U')[0].toUpperCase()}
                </div>
                <ChevronDown size={14} className="text-slate-400" />
              </button>
              {menuOpen && (
                <div className="absolute right-0 mt-2 w-52 card p-1.5 shadow-lg z-20 animate-fade-in">
                  <div className="px-2.5 py-2 border-b border-surface-700 mb-1">
                    <p className="text-sm font-medium text-slate-800 truncate">{user.full_name || 'User'}</p>
                    <p className="text-xs text-slate-500 truncate">{user.email}</p>
                  </div>
                  <button
                    onClick={logout}
                    className="w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-sm text-red-600 hover:bg-red-50 transition-colors"
                  >
                    <LogOut size={14} /> Logout
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>

        {/* Page content */}
        <div className="flex-1 overflow-y-auto overflow-x-hidden p-3 md:p-6">
          <Outlet />
        </div>
      </main>
    </div>
  )
}

// Honest data-freshness pill: green only while data really arrived recently.
// Refresh is every 60 s, so > 150 s without a successful fetch = stale.
function LiveStatus({ now, lastUpdated, error }) {
  const age = lastUpdated ? Math.max(0, Math.round((now - lastUpdated) / 1000)) : null
  const ago = age == null ? '' : age < 60 ? `${age}s ago` : `${Math.floor(age / 60)}m ago`
  let cls = 'bg-emerald-50 border-emerald-200 text-emerald-700', dot = 'pulse-dot green', text = `Live${ago ? ' · ' + ago : ''}`
  let tip = 'Data refreshed automatically every 60 seconds'
  if (error) {
    cls = 'bg-red-50 border-red-200 text-red-700'; dot = 'pulse-dot red'
    text = `Data error${ago ? ' · last good ' + ago : ''}`
    tip = 'The last refresh failed. Numbers on screen may be out of date.'
  } else if (age == null || age > 150) {
    cls = 'bg-amber-50 border-amber-200 text-amber-800'; dot = 'w-2 h-2 rounded-full bg-amber-500'
    text = age == null ? 'Waiting for data' : `Stale · ${ago}`
    tip = 'No successful refresh recently. Numbers on screen may be out of date.'
  }
  return (
    <div role="status" aria-live="polite" title={tip}
         className={`hidden lg:flex items-center gap-1.5 px-3 py-1.5 rounded-lg border ${cls}`}>
      <span className={dot} />
      <span className="text-xs font-medium tabular-nums">{text}</span>
    </div>
  )
}
