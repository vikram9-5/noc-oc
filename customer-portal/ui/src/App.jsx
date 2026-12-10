import { Routes, Route, Navigate } from 'react-router-dom'
import Layout from './components/Layout'
import Login from './pages/Login'
import Dashboard from './pages/Dashboard'
import Incidents from './pages/Incidents'
import RootCause from './pages/RootCause'
import Tickets from './pages/Tickets'
import Metrics from './pages/Metrics'
import SLA from './pages/SLA'
import Reports from './pages/Reports'
import Admin from './pages/Admin'
import Assistant from './pages/Assistant'
import SOPs from './pages/SOPs'
import Wazuh from './pages/Wazuh'
import RemoteDesktop from './pages/RemoteDesktop'
import PatchScripts from './pages/PatchScripts'

function PrivateRoute({ children }) {
  const token = localStorage.getItem('token')
  return token ? children : <Navigate to="/login" replace />
}

function AdminRoute({ children }) {
  const user = JSON.parse(localStorage.getItem('user') || '{}')
  const token = localStorage.getItem('token')
  if (!token) return <Navigate to="/login" replace />
  if (!user.is_admin) return <Navigate to="/" replace />
  return children
}

// NVR-only customers: dashboard (NVR card) and AI Assistant only. The API
// enforces the same rule; this just avoids pages full of 403s.
function FullRoute({ children }) {
  const user = JSON.parse(localStorage.getItem('user') || '{}')
  if (!user.is_admin && user.tenant?.nvr_only) return <Navigate to="/" replace />
  return children
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/" element={<PrivateRoute><Layout /></PrivateRoute>}>
        <Route index element={<Dashboard />} />
        <Route path="incidents" element={<FullRoute><Incidents /></FullRoute>} />
        <Route path="root-cause" element={<FullRoute><RootCause /></FullRoute>} />
        <Route path="tickets" element={<FullRoute><Tickets /></FullRoute>} />
        <Route path="metrics" element={<FullRoute><Metrics /></FullRoute>} />
        <Route path="sla" element={<FullRoute><SLA /></FullRoute>} />
        <Route path="reports" element={<FullRoute><Reports /></FullRoute>} />
        <Route path="assistant" element={<Assistant />} />
        <Route path="sop" element={<FullRoute><SOPs /></FullRoute>} />
        <Route path="admin" element={<AdminRoute><Admin /></AdminRoute>} />
        <Route path="wazuh" element={<AdminRoute><Wazuh /></AdminRoute>} />
        <Route path="remote-desktop" element={<AdminRoute><RemoteDesktop /></AdminRoute>} />
        <Route path="patch" element={<AdminRoute><PatchScripts /></AdminRoute>} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}
