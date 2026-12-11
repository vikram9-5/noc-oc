import axios from 'axios'

const api = axios.create({ baseURL: '/api' })

// Attach JWT token to every request
api.interceptors.request.use(cfg => {
  const token = localStorage.getItem('token')
  if (token) cfg.headers.Authorization = `Bearer ${token}`
  return cfg
})

// Auto-logout on 401
api.interceptors.response.use(
  r => r,
  err => {
    if (err.response?.status === 401) {
      localStorage.removeItem('token')
      localStorage.removeItem('user')
      window.location.href = '/portal/login'
    }
    return Promise.reject(err)
  }
)

export const authApi = {
  login: (email, password, otp) => api.post('/auth/login', { email, password, otp: otp || undefined }),
  mfaStatus: () => api.get('/auth/mfa/status'),
  mfaSetup: () => api.post('/auth/mfa/setup'),
  mfaEnable: (code) => api.post('/auth/mfa/enable', { code }),
  mfaDisable: (code) => api.post('/auth/mfa/disable', { code }),
  mfaUsers: () => api.get('/auth/mfa/users'),
  mfaReset: (uid) => api.post(`/auth/mfa/users/${uid}/reset`),
  me: () => api.get('/auth/me'),
}

export const dashboardApi = {
  get: () => api.get('/dashboard'),
  trend: (hours = 24) => api.get('/dashboard/trend', { params: { hours } }),
  nvr: () => api.get('/dashboard/nvr'),
  nvrPdf: () => api.get('/dashboard/nvr/pdf', { responseType: 'blob' }),
  nvrCsv: () => api.get('/dashboard/nvr/csv', { responseType: 'blob' }),
}

export const securityApi = {
  dast: () => api.get('/security/dast'),
  trivy: () => api.get('/security/trivy'),
}

export const hostsApi = {
  list: (deviceType) => api.get('/hosts', { params: deviceType ? { device_type: deviceType } : {} }),
}

export const incidentsApi = {
  list: (params) => api.get('/incidents', { params }),
  active: () => api.get('/incidents/active'),
  rca: () => api.get('/incidents/rca'),
}

export const ticketsApi = {
  list: (params) => api.get('/tickets', { params }),
  summary: () => api.get('/tickets/summary'),
}

export const metricsApi = {
  cpu:     (period) => api.get('/metrics/cpu',     { params: { period } }),
  memory:  (period) => api.get('/metrics/memory',  { params: { period } }),
  disk:    (period) => api.get('/metrics/disk',    { params: { period } }),
  network: (period) => api.get('/metrics/network', { params: { period } }),
}

export const slaApi = {
  // params: { period_type, day?, month?, year? }
  get: (params) => api.get('/sla', { params, timeout: 120000 }),
  export: (params, format) =>
    api.get('/sla/export', { params: { ...params, format }, responseType: 'blob', timeout: 120000 }),
  // GLPI ticket response / resolution SLA, same period params
  tickets: (params) => api.get('/sla/tickets', { params, timeout: 120000 }),
  ticketsExport: (params, format) =>
    api.get('/sla/tickets/export', { params: { ...params, format }, responseType: 'blob', timeout: 120000 }),
}

export const reportsApi = {
  generate: (params) =>
    api.get('/reports/generate', {
      params,
      responseType: 'blob',
    }),
}

export const adminApi = {
  tenants: {
    list:   ()            => api.get('/admin/tenants'),
    create: (data)        => api.post('/admin/tenants', data),
    update: (id, data)    => api.put(`/admin/tenants/${id}`, data),
    delete: (id)          => api.delete(`/admin/tenants/${id}`),
  },
  users: {
    list:   ()     => api.get('/admin/users'),
    create: (data) => api.post('/admin/users', data),
    delete: (id)   => api.delete(`/admin/users/${id}`),
  },
  auditLogs: () => api.get('/admin/audit-logs'),
}

export const sopsApi = {
  list:       (params) => api.get('/sops', { params }),
  categories: ()       => api.get('/sops/categories'),
  // formData: title, category, description, tenant_id, file (PDF)
  upload:     (formData, onUploadProgress) =>
    api.post('/sops', formData, { onUploadProgress, timeout: 300000 }),
  download:   (id)     => api.get(`/sops/${id}/download`, { responseType: 'blob', timeout: 120000 }),
  delete:     (id)     => api.delete(`/sops/${id}`),
}

// AI Assistant -- uses fetch (not axios) because the answer is streamed
// as NDJSON lines and axios can't read a response body incrementally in
// the browser. onEvent gets each {type: tool|token|ping|error|done} object.
export const assistantApi = {
  chat: async (message, history, onEvent, signal) => {
    const res = await fetch('/api/assistant/chat', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${localStorage.getItem('token') || ''}`,
      },
      body: JSON.stringify({ message, history }),
      signal,
    })
    if (res.status === 401) {
      localStorage.removeItem('token')
      localStorage.removeItem('user')
      window.location.href = '/portal/login'
      return
    }
    if (!res.ok) {
      onEvent({ type: 'error', message: res.status === 503 ? 'AI Assistant is turned off.' : 'Request failed. Please try again.' })
      return
    }
    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      let nl
      while ((nl = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, nl).trim()
        buf = buf.slice(nl + 1)
        if (line) onEvent(JSON.parse(line))
      }
    }
  },
}

export default api

export const rdpApi = {
  servers: () => api.get('/rdp/servers'),
}

export const patchApi = {
  devices: () => api.get('/patch/devices'),
  status: () => api.get('/patch/status'),
  scanAll: () => api.post('/patch/autoscan/run'),
  scripts: () => api.get('/patch/scripts'),
  addScript: (b) => api.post('/patch/scripts', b),
  editScript: (id, b) => api.put(`/patch/scripts/${id}`, b),
  start: (b) => api.post('/patch/runs', b),
  runs: () => api.get('/patch/runs'),
  run: (id) => api.get(`/patch/runs/${id}`),
  cancel: (id) => api.post(`/patch/runs/${id}/cancel`),
  csv: (id) => api.get(`/patch/runs/${id}/csv`, { responseType: 'blob' }),
  review: (id, decision, comment) => api.post(`/patch/scripts/${id}/review`, { decision, comment }),
  approvers: () => api.get('/patch/approvers'),
  grantApprover: (user_id) => api.post('/patch/approvers', { user_id }),
  revokeApprover: (uid) => api.delete(`/patch/approvers/${uid}`),
}

export const wazuhApi = {
  status: () => api.get('/wazuh/status'),
  agents: () => api.get('/wazuh/agents'),
  groups: () => api.get('/wazuh/groups'),
  script: (data) => api.post('/wazuh/agents/script', data),
  deleteAgent: (id) => api.delete(`/wazuh/agents/${id}`),
  devices: () => api.get('/wazuh/network-devices'),
  addDevice: (data) => api.post('/wazuh/network-devices', data),
  deviceConfig: (id) => api.get(`/wazuh/network-devices/${id}/config`),
  deleteDevice: (id) => api.delete(`/wazuh/network-devices/${id}`),
  policies: () => api.get('/wazuh/policies'),
  policyPreview: (group, selected) => api.post(`/wazuh/policies/${encodeURIComponent(group)}/preview`, { selected }),
  policySave: (group, selected) => api.put(`/wazuh/policies/${encodeURIComponent(group)}`, { selected }),
  security: (range) => api.get("/wazuh/security/overview", { params: { range } }),
  securityAlerts: (params) => api.get("/wazuh/security/alerts", { params }),
  securityAlert: (index, id) => api.get(`/wazuh/security/alerts/${encodeURIComponent(index)}/${encodeURIComponent(id)}`),
}
