import { useEffect, useState } from 'react'
import { adminApi } from '../api/client'
import { Settings, Plus, Trash2, Users, Building2, X, Eye, EyeOff, ShieldCheck } from 'lucide-react'
import MfaPanel from '../components/MfaPanel'
import toast from 'react-hot-toast'

function Modal({ title, onClose, children }) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm">
      <div className="card w-full max-w-md p-6 animate-slide-up">
        <div className="flex items-center justify-between mb-5">
          <h3 className="text-base font-semibold text-slate-800">{title}</h3>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-700"><X size={18} /></button>
        </div>
        {children}
      </div>
    </div>
  )
}

export default function Admin() {
  const [tab, setTab] = useState('tenants')
  const [tenants, setTenants] = useState([])
  const [users, setUsers] = useState([])
  const [showTenantModal, setShowTenantModal] = useState(false)
  const [showUserModal, setShowUserModal] = useState(false)
  const [editTenant, setEditTenant] = useState(null)
  const [showPass, setShowPass] = useState(false)

  const [tenantForm, setTenantForm] = useState({ name: '', slug: '', zabbix_hostgroup: '', glpi_entity_id: 0, report_email: '', report_schedule: '', nvr_only: false })
  const [userForm, setUserForm] = useState({ email: '', full_name: '', password: '', tenant_id: '', is_admin: false })

  const load = async () => {
    const [t, u] = await Promise.all([adminApi.tenants.list(), adminApi.users.list()])
    setTenants(t.data || [])
    setUsers(u.data || [])
  }

  useEffect(() => { load() }, [])

  const saveTenant = async () => {
    try {
      if (editTenant) {
        await adminApi.tenants.update(editTenant.id, tenantForm)
        toast.success('Tenant updated')
      } else {
        await adminApi.tenants.create(tenantForm)
        toast.success('Tenant created')
      }
      setShowTenantModal(false); setEditTenant(null)
      setTenantForm({ name: '', slug: '', zabbix_hostgroup: '', glpi_entity_id: 0, report_email: '', report_schedule: '', nvr_only: false })
      load()
    } catch (e) { toast.error(e.response?.data?.detail || 'Failed') }
  }

  const deleteTenant = async (id) => {
    if (!confirm('Delete this tenant? All linked users will lose access.')) return
    try { await adminApi.tenants.delete(id); toast.success('Deleted'); load() }
    catch { toast.error('Failed to delete') }
  }

  const saveUser = async () => {
    try {
      await adminApi.users.create({ ...userForm, tenant_id: +userForm.tenant_id })
      toast.success('User created')
      setShowUserModal(false)
      setUserForm({ email: '', full_name: '', password: '', tenant_id: '', is_admin: false })
      load()
    } catch (e) { toast.error(e.response?.data?.detail || 'Failed') }
  }

  const deleteUser = async (id) => {
    if (!confirm('Delete this user?')) return
    try { await adminApi.users.delete(id); toast.success('Deleted'); load() }
    catch { toast.error('Failed to delete') }
  }

  const openEditTenant = (t) => {
    setEditTenant(t)
    setTenantForm({ name: t.name, slug: t.slug, zabbix_hostgroup: t.zabbix_hostgroup, glpi_entity_id: t.glpi_entity_id, report_email: t.report_email || '', report_schedule: t.report_schedule || '', nvr_only: !!t.nvr_only })
    setShowTenantModal(true)
  }

  return (
    <div className="space-y-5 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
          <Settings className="text-brand-400" size={22} /> Admin Panel
        </h1>
        <p className="text-sm text-slate-500 mt-0.5">Manage customers, users, and access</p>
      </div>

      {/* Tabs */}
      <div className="flex gap-1 card p-1 w-fit">
        {[['tenants', Building2, 'Customers'], ['users', Users, 'Users'], ['mfa', ShieldCheck, 'MFA']].map(([key, Icon, label]) => (
          <button key={key} onClick={() => setTab(key)}
            className={`flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-all ${
              tab === key ? 'bg-brand-500 text-white shadow shadow-brand-500/30' : 'text-slate-400 hover:text-slate-800'
            }`}
          >
            <Icon size={15} /> {label}
          </button>
        ))}
      </div>

      {tab === 'mfa' && <MfaPanel />}

      {/* Tenants */}
      {tab === 'tenants' && (
        <div className="space-y-4">
          <div className="flex justify-between items-center">
            <p className="text-sm text-slate-400">{tenants.length} customer tenant(s)</p>
            <button onClick={() => { setEditTenant(null); setTenantForm({ name: '', slug: '', zabbix_hostgroup: '', glpi_entity_id: 0, report_email: '', report_schedule: '', nvr_only: false }); setShowTenantModal(true) }} className="btn-primary text-sm">
              <Plus size={15} /> Add Customer
            </button>
          </div>
          <div className="card overflow-hidden">
            <table className="table">
              <thead><tr><th>Name</th><th>Slug</th><th>Zabbix Hostgroup</th><th>GLPI Entity</th><th>Report Email</th><th>Actions</th></tr></thead>
              <tbody>
                {tenants.map(t => (
                  <tr key={t.id}>
                    <td className="font-medium text-slate-800">{t.name}</td>
                    <td className="font-mono text-xs text-slate-400">{t.slug}</td>
                    <td className="text-slate-400 text-xs font-mono">{t.zabbix_hostgroup || '—'}</td>
                    <td className="text-slate-400 text-xs">{t.glpi_entity_id}</td>
                    <td className="text-slate-400 text-xs">{t.report_email || '—'}</td>
                    <td>
                      <div className="flex gap-2">
                        <button onClick={() => openEditTenant(t)} className="btn-ghost text-xs py-1 px-2">Edit</button>
                        {t.slug !== 'admin' && <button onClick={() => deleteTenant(t.id)} className="btn-danger text-xs py-1 px-2"><Trash2 size={12} /></button>}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Users */}
      {tab === 'users' && (
        <div className="space-y-4">
          <div className="flex justify-between items-center">
            <p className="text-sm text-slate-400">{users.length} user(s)</p>
            <button onClick={() => setShowUserModal(true)} className="btn-primary text-sm">
              <Plus size={15} /> Add User
            </button>
          </div>
          <div className="card overflow-hidden">
            <table className="table">
              <thead><tr><th>Email</th><th>Name</th><th>Customer</th><th>Role</th><th>Last Login</th><th></th></tr></thead>
              <tbody>
                {users.map(u => (
                  <tr key={u.id}>
                    <td className="font-mono text-xs text-slate-700">{u.email}</td>
                    <td className="font-medium text-slate-800">{u.full_name || '—'}</td>
                    <td className="text-slate-400 text-xs">{u.tenant?.name || '—'}</td>
                    <td><span className={u.is_admin ? 'badge-blue' : 'badge-gray'}>{u.is_admin ? 'Admin' : 'Customer'}</span></td>
                    <td className="font-mono text-xs text-slate-500">{u.last_login ? new Date(u.last_login).toLocaleDateString() : 'Never'}</td>
                    <td><button onClick={() => deleteUser(u.id)} className="btn-danger text-xs py-1 px-2"><Trash2 size={12} /></button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Tenant Modal */}
      {showTenantModal && (
        <Modal title={editTenant ? 'Edit Customer' : 'Add Customer'} onClose={() => setShowTenantModal(false)}>
          <div className="space-y-4">
            {[['name', 'Customer Name', 'Acme Corp'], ['slug', 'Slug (URL-safe)', 'acme-corp'], ['zabbix_hostgroup', 'Zabbix Hostgroup', 'Customer-AcmeCorp']].map(([key, label, ph]) => (
              <div key={key}>
                <label className="block text-xs text-slate-400 mb-1.5">{label}</label>
                <input value={tenantForm[key]} onChange={e => setTenantForm(f => ({ ...f, [key]: e.target.value }))} placeholder={ph} className="input" />
              </div>
            ))}
            <div>
              <label className="block text-xs text-slate-400 mb-1.5">GLPI Entity ID</label>
              <input type="number" value={tenantForm.glpi_entity_id} onChange={e => setTenantForm(f => ({ ...f, glpi_entity_id: +e.target.value }))} className="input" />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1.5">Report Email (optional)</label>
              <input type="email" value={tenantForm.report_email} onChange={e => setTenantForm(f => ({ ...f, report_email: e.target.value }))} className="input" placeholder="client@company.com" />
            </div>
            <label className="flex items-center gap-2 text-sm text-slate-600">
              <input type="checkbox" checked={tenantForm.nvr_only} onChange={e => setTenantForm(f => ({ ...f, nvr_only: e.target.checked }))} />
              NVR only (dashboard CCTV/NVR card + AI Assistant)
            </label>
            <div className="flex gap-3 pt-2">
              <button onClick={saveTenant} className="btn-primary flex-1 justify-center">{editTenant ? 'Update' : 'Create'}</button>
              <button onClick={() => setShowTenantModal(false)} className="btn-ghost flex-1 justify-center">Cancel</button>
            </div>
          </div>
        </Modal>
      )}

      {/* User Modal */}
      {showUserModal && (
        <Modal title="Add User" onClose={() => setShowUserModal(false)}>
          <div className="space-y-4">
            <div>
              <label className="block text-xs text-slate-400 mb-1.5">Email</label>
              <input type="email" value={userForm.email} onChange={e => setUserForm(f => ({ ...f, email: e.target.value }))} className="input" />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1.5">Full Name</label>
              <input value={userForm.full_name} onChange={e => setUserForm(f => ({ ...f, full_name: e.target.value }))} className="input" />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1.5">Password</label>
              <div className="relative">
                <input type={showPass ? 'text' : 'password'} value={userForm.password} onChange={e => setUserForm(f => ({ ...f, password: e.target.value }))} className="input pr-9" />
                <button type="button" onClick={() => setShowPass(!showPass)} className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-500">
                  {showPass ? <EyeOff size={14} /> : <Eye size={14} />}
                </button>
              </div>
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1.5">Customer</label>
              <select value={userForm.tenant_id} onChange={e => setUserForm(f => ({ ...f, tenant_id: e.target.value }))} className="input">
                <option value="">Select customer…</option>
                {tenants.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </div>
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={userForm.is_admin} onChange={e => setUserForm(f => ({ ...f, is_admin: e.target.checked }))} className="rounded" />
              <span className="text-sm text-slate-700">Grant admin access</span>
            </label>
            <div className="flex gap-3 pt-2">
              <button onClick={saveUser} className="btn-primary flex-1 justify-center">Create User</button>
              <button onClick={() => setShowUserModal(false)} className="btn-ghost flex-1 justify-center">Cancel</button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  )
}
