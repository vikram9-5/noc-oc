import { useEffect, useMemo, useRef, useState } from 'react'
import { sopsApi, adminApi } from '../api/client'
import { BookOpen, Download, Upload, Trash2, Search, Loader2, FileText, X } from 'lucide-react'
import toast from 'react-hot-toast'

const MAX_MB = 20

function fmtSize(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

function fmtDate(s) {
  if (!s) return '—'
  const d = new Date(s.replace(' ', 'T'))
  return isNaN(d) ? s : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
}

const EMPTY_FORM = { title: '', category: 'Other', description: '', tenant_id: 0 }

export default function SOPs() {
  const user = JSON.parse(localStorage.getItem('user') || '{}')
  const isAdmin = !!user.is_admin

  const [sops, setSops] = useState([])
  const [categories, setCategories] = useState([])
  const [tenants, setTenants] = useState([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('')
  const [downloading, setDownloading] = useState(null)

  const [showUpload, setShowUpload] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [file, setFile] = useState(null)
  const [progress, setProgress] = useState(null)
  const fileRef = useRef(null)

  const load = async () => {
    try {
      const r = await sopsApi.list()
      setSops(r.data)
      window.dispatchEvent(new CustomEvent('portal:updated'))
    } catch {
      toast.error('Could not load SOPs')
    }
    setLoading(false)
  }

  useEffect(() => {
    load()
    sopsApi.categories().then(r => setCategories(r.data)).catch(() => {})
    if (isAdmin) adminApi.tenants.list().then(r => setTenants(r.data)).catch(() => {})
    window.addEventListener('portal:refresh', load)
    return () => window.removeEventListener('portal:refresh', load)
  }, [])

  // Filter in the browser: the list is small and this keeps typing instant.
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    return sops.filter(s =>
      (!category || s.category === category) &&
      (!q || `${s.title} ${s.description} ${s.filename}`.toLowerCase().includes(q)))
  }, [sops, query, category])

  const counts = useMemo(() => {
    const c = {}
    sops.forEach(s => { c[s.category] = (c[s.category] || 0) + 1 })
    return c
  }, [sops])

  const download = async (s) => {
    setDownloading(s.id)
    try {
      const resp = await sopsApi.download(s.id)
      const url = URL.createObjectURL(new Blob([resp.data], { type: 'application/pdf' }))
      const a = document.createElement('a')
      a.href = url
      a.download = s.filename
      a.click()
      URL.revokeObjectURL(url)
    } catch {
      toast.error('Download failed. The file may have been removed.')
    }
    setDownloading(null)
  }

  const remove = async (s) => {
    if (!confirm(`Delete SOP "${s.title}"? This removes the PDF for everyone.`)) return
    try {
      await sopsApi.delete(s.id)
      toast.success('SOP deleted')
      load()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Failed to delete')
    }
  }

  const pickFile = (f) => {
    if (!f) return
    if (!f.name.toLowerCase().endsWith('.pdf')) { toast.error('Only PDF files can be uploaded'); return }
    if (f.size > MAX_MB * 1024 * 1024) { toast.error(`PDF is larger than ${MAX_MB} MB`); return }
    setFile(f)
    if (!form.title) setForm(v => ({ ...v, title: f.name.replace(/\.pdf$/i, '').replace(/[_-]+/g, ' ') }))
  }

  const closeUpload = () => {
    if (progress !== null) return
    setShowUpload(false); setForm(EMPTY_FORM); setFile(null)
  }

  const upload = async () => {
    if (!form.title.trim()) { toast.error('Enter a title'); return }
    if (!file) { toast.error('Choose a PDF file'); return }
    const fd = new FormData()
    fd.append('title', form.title.trim())
    fd.append('category', form.category)
    fd.append('description', form.description)
    fd.append('tenant_id', String(form.tenant_id || 0))
    fd.append('file', file)
    setProgress(0)
    try {
      await sopsApi.upload(fd, e => e.total && setProgress(Math.round((e.loaded / e.total) * 100)))
      toast.success('SOP uploaded')
      setProgress(null)
      setShowUpload(false); setForm(EMPTY_FORM); setFile(null)
      load()
    } catch (e) {
      setProgress(null)
      toast.error(e.response?.data?.detail || 'Upload failed')
    }
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
            <BookOpen className="text-brand-400" size={22} /> SOP Library
          </h1>
          <p className="text-sm text-slate-500 mt-0.5">
            Step-by-step troubleshooting guides. Download the SOP for the issue you are facing.
          </p>
        </div>
        {isAdmin && (
          <button onClick={() => setShowUpload(true)} className="btn-primary">
            <Upload size={15} /> Upload SOP
          </button>
        )}
      </div>

      {/* Search + category filter */}
      <div className="card p-4 space-y-3">
        <div className="relative">
          <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
          <input
            id="sop-search"
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder="Search SOPs, e.g. link down, NVR offline, disk full"
            className="input pl-9"
          />
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            onClick={() => setCategory('')}
            className={`px-3 py-1 text-xs font-medium rounded-lg border transition-colors ${
              !category ? 'bg-brand-500 text-white border-brand-500' : 'border-surface-600 text-slate-500 hover:text-slate-800'}`}
          >
            All ({sops.length})
          </button>
          {categories.filter(c => counts[c]).map(c => (
            <button
              key={c}
              onClick={() => setCategory(c === category ? '' : c)}
              className={`px-3 py-1 text-xs font-medium rounded-lg border transition-colors ${
                category === c ? 'bg-brand-500 text-white border-brand-500' : 'border-surface-600 text-slate-500 hover:text-slate-800'}`}
            >
              {c} ({counts[c]})
            </button>
          ))}
        </div>
      </div>

      {/* List */}
      <div className="card overflow-hidden">
        {loading ? (
          <div className="py-16 flex justify-center"><Loader2 className="animate-spin text-slate-400" /></div>
        ) : visible.length === 0 ? (
          <div className="py-14 text-center px-6">
            <FileText className="w-10 h-10 text-slate-300 mx-auto mb-3" />
            <p className="text-sm font-medium text-slate-700">
              {sops.length === 0 ? 'No SOPs uploaded yet' : 'No SOP matches your search'}
            </p>
            <p className="text-xs text-slate-400 mt-1">
              {sops.length === 0
                ? (isAdmin ? 'Use "Upload SOP" to add the first troubleshooting guide as a PDF.' : 'Your support team has not added any guides yet.')
                : 'Try a different word or clear the category filter.'}
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>SOP</th><th>Category</th>
                  {isAdmin && <th>Visible to</th>}
                  <th>Size</th><th>Added</th><th></th>
                </tr>
              </thead>
              <tbody>
                {visible.map(s => (
                  <tr key={s.id}>
                    <td className="min-w-[240px]">
                      <p className="font-medium text-slate-800">{s.title}</p>
                      {s.description && <p className="text-xs text-slate-500 mt-0.5 line-clamp-2">{s.description}</p>}
                      <p className="text-[11px] text-slate-400 font-mono mt-0.5 truncate max-w-[320px]" title={s.filename}>{s.filename}</p>
                    </td>
                    <td><span className="badge-blue whitespace-nowrap">{s.category}</span></td>
                    {isAdmin && <td className="text-xs text-slate-500 whitespace-nowrap">{s.tenant_name}</td>}
                    <td className="font-mono text-xs text-slate-500 whitespace-nowrap">{fmtSize(s.size_bytes)}</td>
                    <td className="text-xs text-slate-500 whitespace-nowrap">
                      {fmtDate(s.created_at)}
                      {s.uploaded_by && <span className="block text-[11px] text-slate-400">by {s.uploaded_by}</span>}
                    </td>
                    <td className="whitespace-nowrap text-right">
                      <div className="inline-flex gap-2">
                        <button onClick={() => download(s)} disabled={downloading === s.id} className="btn-primary text-xs py-1.5 px-3">
                          {downloading === s.id ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />} Download
                        </button>
                        {isAdmin && (
                          <button onClick={() => remove(s)} className="btn-danger text-xs py-1.5 px-2" title="Delete SOP">
                            <Trash2 size={13} />
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Upload dialog (admin) */}
      {showUpload && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onMouseDown={closeUpload}>
          <div className="card w-full max-w-lg p-6 space-y-4 animate-fade-in" onMouseDown={e => e.stopPropagation()}>
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold text-slate-800">Upload SOP</h2>
              <button onClick={closeUpload} className="text-slate-400 hover:text-slate-700" aria-label="Close"><X size={18} /></button>
            </div>

            <div
              onClick={() => fileRef.current?.click()}
              onDragOver={e => e.preventDefault()}
              onDrop={e => { e.preventDefault(); pickFile(e.dataTransfer.files?.[0]) }}
              className="cursor-pointer rounded-xl border-2 border-dashed border-surface-600 hover:border-brand-400 p-6 text-center transition-colors"
            >
              <Upload className="w-7 h-7 text-slate-400 mx-auto mb-2" />
              {file ? (
                <p className="text-sm font-medium text-slate-800 break-all">{file.name} <span className="text-slate-400 font-normal">· {fmtSize(file.size)}</span></p>
              ) : (
                <p className="text-sm text-slate-500">Drop a PDF here or <span className="text-brand-600 font-medium">browse</span> (max {MAX_MB} MB)</p>
              )}
              <input id="sop-file" ref={fileRef} type="file" accept=".pdf,application/pdf" className="hidden"
                     onChange={e => pickFile(e.target.files?.[0])} />
            </div>

            <div>
              <label htmlFor="sop-title" className="block text-xs text-slate-500 mb-1.5">Title</label>
              <input id="sop-title" value={form.title} maxLength={200}
                     onChange={e => setForm(v => ({ ...v, title: e.target.value }))}
                     placeholder="Switch port link down – troubleshooting" className="input" />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label htmlFor="sop-category" className="block text-xs text-slate-500 mb-1.5">Category</label>
                <select id="sop-category" value={form.category} onChange={e => setForm(v => ({ ...v, category: e.target.value }))} className="input">
                  {categories.map(c => <option key={c} value={c}>{c}</option>)}
                </select>
              </div>
              <div>
                <label htmlFor="sop-tenant" className="block text-xs text-slate-500 mb-1.5">Visible to</label>
                <select id="sop-tenant" value={form.tenant_id} onChange={e => setForm(v => ({ ...v, tenant_id: +e.target.value }))} className="input">
                  <option value={0}>All customers</option>
                  {tenants.map(t => <option key={t.id} value={t.id}>{t.name} only</option>)}
                </select>
              </div>
            </div>

            <div>
              <label htmlFor="sop-desc" className="block text-xs text-slate-500 mb-1.5">When to use it (optional)</label>
              <textarea id="sop-desc" rows={3} value={form.description} maxLength={2000}
                        onChange={e => setForm(v => ({ ...v, description: e.target.value }))}
                        placeholder="e.g. Use when Zabbix shows 'Interface …: Link down' on a switch"
                        className="input resize-y" />
            </div>

            {progress !== null && (
              <div className="h-1.5 rounded-full bg-surface-700 overflow-hidden">
                <div className="h-full bg-brand-500 transition-all" style={{ width: `${progress}%` }} />
              </div>
            )}

            <div className="flex justify-end gap-2 pt-1">
              <button onClick={closeUpload} disabled={progress !== null} className="btn-ghost">Cancel</button>
              <button onClick={upload} disabled={progress !== null} className="btn-primary">
                {progress !== null ? <><Loader2 size={15} className="animate-spin" /> Uploading {progress}%</> : <><Upload size={15} /> Upload</>}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
