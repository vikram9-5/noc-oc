// Single source of truth for Zabbix severity styling. Disaster and High are
// deliberately different (solid red vs orange) so operators can tell them apart.
export const SEVERITY_BADGE = {
  Disaster: 'sev-disaster', High: 'sev-high', Average: 'sev-average',
  Warning: 'sev-warning', Information: 'sev-info', 'Not classified': 'sev-none',
}
export const SEVERITY_DOT = {
  Disaster: 'bg-sev-disaster', High: 'bg-sev-high', Average: 'bg-sev-average',
  Warning: 'bg-sev-warning', Information: 'bg-sev-info', 'Not classified': 'bg-sev-none',
}
export const severityBadge = s => SEVERITY_BADGE[s] || 'sev-none'
export const severityDot = s => SEVERITY_DOT[s] || 'bg-sev-none'
