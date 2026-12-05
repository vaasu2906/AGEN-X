import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Activity,
  Clock3,
  Database,
  Key,
  Mail,
  RefreshCw,
  Shield,
  Trash2,
  UserCheck,
  UserPlus,
  Users,
  Workflow,
} from 'lucide-react'
import Button from '../components/common/Button'
import StatusBadge from '../components/common/StatusBadge'
import { useAuth } from '../context/AuthContext'
import api from '../lib/api'

function formatRelTime(iso) {
  if (!iso) return 'No recent activity'
  const ts = new Date(iso).getTime()
  if (!Number.isFinite(ts)) return String(iso)
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000))
  if (diffSec < 60) return `${diffSec}s ago`
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`
  return new Date(ts).toLocaleString()
}

function statusPillClass(status) {
  const s = String(status || '').toLowerCase()
  if (s === 'active' || s === 'completed' || s === 'sent') return 'border-lime/25 bg-lime/10 text-lime'
  if (s === 'running' || s === 'awaiting_approval') return 'border-amber-400/30 bg-amber-400/10 text-amber-200'
  if (s === 'failed' || s === 'rejected') return 'border-red-400/30 bg-red-400/10 text-red-200'
  return 'border-line bg-white/[.04] text-[#9b9c94]'
}

export default function UsersActivityPage() {
  const { user: currentUser } = useAuth()
  const [users, setUsers] = useState([])
  const [events, setEvents] = useState([])
  const [selectedEmail, setSelectedEmail] = useState('')
  const [search, setSearch] = useState('')
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  // Admin user creation & password reset state
  const [showCreate, setShowCreate] = useState(false)
  const [newUser, setNewUser] = useState({ name: '', email: '', password: '', role: 'operator' })
  const [resetEmail, setResetEmail] = useState('')
  const [resetPassword, setResetPassword] = useState('')
  const [busyAction, setBusyAction] = useState(false)

  const loadData = useCallback(async (emailFilter = selectedEmail) => {
    setRefreshing(true)
    setError('')
    try {
      const [usersRes, activityRes] = await Promise.all([
        api.getAdminUsers(),
        api.getAdminActivity(emailFilter, 150),
      ])
      setUsers(usersRes?.users || [])
      setEvents(activityRes?.events || [])
    } catch (err) {
      setError(err?.message || 'Failed to load user activity data.')
    } finally {
      setLoading(false)
      setRefreshing(false)
    }
  }, [selectedEmail])

  useEffect(() => {
    loadData(selectedEmail)
    const interval = setInterval(() => loadData(selectedEmail), 5000)
    return () => clearInterval(interval)
  }, [loadData, selectedEmail])

  async function handleCreateUser(e) {
    e.preventDefault()
    if (busyAction) return
    setBusyAction(true)
    setError('')
    setNotice('')
    try {
      await api.adminCreateUser(newUser)
      setNotice(`Created user ${newUser.email} (${newUser.role}).`)
      setNewUser({ name: '', email: '', password: '', role: 'operator' })
      setShowCreate(false)
      await loadData(selectedEmail)
    } catch (err) {
      setError(err?.message || 'Failed to create user.')
    } finally {
      setBusyAction(false)
    }
  }

  async function handleRoleChange(email, nextRole) {
    if (busyAction) return
    setBusyAction(true)
    setError('')
    setNotice('')
    try {
      await api.adminUpdateUser(email, { role: nextRole })
      setNotice(`Updated role for ${email} to ${nextRole}.`)
      await loadData(selectedEmail)
    } catch (err) {
      setError(err?.message || 'Failed to update user role.')
    } finally {
      setBusyAction(false)
    }
  }

  async function handleResetPassword(e) {
    e.preventDefault()
    if (!resetEmail || !resetPassword || busyAction) return
    setBusyAction(true)
    setError('')
    setNotice('')
    try {
      await api.adminUpdateUser(resetEmail, { password: resetPassword })
      setNotice(`Password reset for ${resetEmail}.`)
      setResetEmail('')
      setResetPassword('')
    } catch (err) {
      setError(err?.message || 'Failed to reset password.')
    } finally {
      setBusyAction(false)
    }
  }

  async function handleDeleteUser(email) {
    if (busyAction) return
    setBusyAction(true)
    setError('')
    setNotice('')
    try {
      await api.adminDeleteUser(email)
      if (selectedEmail === email) setSelectedEmail('')
      setNotice(`Deleted user ${email}.`)
      await loadData('')
    } catch (err) {
      setError(err?.message || 'Failed to delete user.')
    } finally {
      setBusyAction(false)
    }
  }

  const filteredUsers = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return users
    return users.filter(
      (u) =>
        String(u.name || '').toLowerCase().includes(q) ||
        String(u.email || '').toLowerCase().includes(q) ||
        String(u.current_activity?.summary || '').toLowerCase().includes(q),
    )
  }, [users, search])

  const activeCount = users.filter((u) => u.status === 'active').length
  const totalWorkflows = users.reduce((acc, u) => acc + (u.stats?.workflows || 0), 0)
  const totalEmails = users.reduce((acc, u) => acc + (u.stats?.emails || 0), 0)

  return (
    <div className="mx-auto max-w-[1380px] px-5 pb-16 pt-8 sm:px-8">
      <div className="mb-6 flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <div className="mb-2 inline-flex items-center gap-2 rounded-full border border-lime/20 bg-lime/[.06] px-3 py-1 text-[10px] font-bold tracking-[.12em] text-lime">
            <Shield size={12} /> ADMIN MONITOR &amp; USER MANAGEMENT
          </div>
          <h1 className="font-display text-2xl font-semibold tracking-tight text-[#f1f1eb] sm:text-3xl">
            Users, Roles &amp; Live Activity
          </h1>
          <p className="mt-1 text-xs text-[#8a8b83]">
            Manage registered accounts, roles, passwords, GitHub connections, and live actions across the workspace.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => setShowCreate((v) => !v)}>
            <UserPlus size={14} /> {showCreate ? 'Close' : 'Add User'}
          </Button>
          {selectedEmail && (
            <Button variant="secondary" onClick={() => setSelectedEmail('')}>
              Show all users
            </Button>
          )}
          <Button variant="secondary" loading={refreshing} onClick={() => loadData(selectedEmail)}>
            <RefreshCw size={14} /> Refresh
          </Button>
        </div>
      </div>

      {/* Storage Architecture Notice */}
      <div className="mb-5 flex items-start gap-3 rounded-xl border border-line bg-[#141512] p-3.5 text-[11px] text-[#b4b5ad]">
        <Database size={16} className="mt-0.5 shrink-0 text-lime" />
        <div>
          <span className="font-semibold text-[#ecece5]">Active Storage Backend (Local Embedded Storage — Zero External DB Credentials Needed):</span>{' '}
          Users &amp; roles in <code className="text-lime">data/users.json</code> · User activity in <code className="text-lime">data/user_activity.json</code> ·
          Sealed GitHub PATs in <code className="text-lime">data/github_tokens.json</code> · Business invoices SQLite DB at <code className="text-lime">data/agentic.db</code> (no password).
        </div>
      </div>

      {notice && (
        <div className="mb-4 rounded-xl border border-lime/30 bg-lime/[.07] px-4 py-2.5 text-xs text-lime">
          {notice}
        </div>
      )}
      {error && (
        <div role="alert" className="mb-5 rounded-xl border border-red-400/25 bg-red-950/25 px-4 py-3 text-xs text-red-200">
          {error}
        </div>
      )}

      {showCreate && (
        <form onSubmit={handleCreateUser} className="mb-6 grid gap-3 rounded-2xl border border-lime/25 bg-[#171815] p-4 sm:grid-cols-5">
          <input
            type="text"
            placeholder="Full name"
            value={newUser.name}
            onChange={(e) => setNewUser({ ...newUser, name: e.target.value })}
            className="rounded-lg border border-line bg-[#11120f] px-3 py-2 text-xs text-white outline-none focus:border-lime/50"
          />
          <input
            type="email"
            required
            placeholder="Email address"
            value={newUser.email}
            onChange={(e) => setNewUser({ ...newUser, email: e.target.value })}
            className="rounded-lg border border-line bg-[#11120f] px-3 py-2 text-xs text-white outline-none focus:border-lime/50"
          />
          <input
            type="password"
            required
            placeholder="Password (min 6 chars)"
            value={newUser.password}
            onChange={(e) => setNewUser({ ...newUser, password: e.target.value })}
            className="rounded-lg border border-line bg-[#11120f] px-3 py-2 text-xs text-white outline-none focus:border-lime/50"
          />
          <select
            value={newUser.role}
            onChange={(e) => setNewUser({ ...newUser, role: e.target.value })}
            className="rounded-lg border border-line bg-[#11120f] px-3 py-2 text-xs text-white outline-none focus:border-lime/50"
          >
            <option value="operator">operator</option>
            <option value="admin">admin</option>
            <option value="user">user</option>
          </select>
          <Button type="submit" loading={busyAction}>Create Account</Button>
        </form>
      )}

      {resetEmail && (
        <form onSubmit={handleResetPassword} className="mb-6 flex flex-wrap items-center gap-3 rounded-2xl border border-amber-400/30 bg-[#1b1a12] p-4">
          <span className="text-xs text-amber-200">Reset password for <strong>{resetEmail}</strong>:</span>
          <input
            type="password"
            required
            placeholder="New password (min 6 chars)"
            value={resetPassword}
            onChange={(e) => setResetPassword(e.target.value)}
            className="flex-1 min-w-[200px] rounded-lg border border-line bg-[#11120f] px-3 py-2 text-xs text-white outline-none focus:border-lime/50"
          />
          <Button type="submit" loading={busyAction}>Save Password</Button>
          <Button type="button" variant="secondary" onClick={() => { setResetEmail(''); setResetPassword('') }}>Cancel</Button>
        </form>
      )}

      <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-xl border border-line bg-[#171815] p-4">
          <div className="mb-2 flex items-center gap-2 text-[11px] text-[#8c8d86]">
            <Users size={14} /> Total Users
          </div>
          <p className="font-display text-2xl font-bold text-[#efefe9]">{users.length}</p>
        </div>
        <div className="rounded-xl border border-line bg-[#171815] p-4">
          <div className="mb-2 flex items-center gap-2 text-[11px] text-[#8c8d86]">
            <UserCheck size={14} className="text-lime" /> Active Recently
          </div>
          <p className="font-display text-2xl font-bold text-lime">{activeCount}</p>
        </div>
        <div className="rounded-xl border border-line bg-[#171815] p-4">
          <div className="mb-2 flex items-center gap-2 text-[11px] text-[#8c8d86]">
            <Workflow size={14} /> Workflows Run
          </div>
          <p className="font-display text-2xl font-bold text-[#efefe9]">{totalWorkflows}</p>
        </div>
        <div className="rounded-xl border border-line bg-[#171815] p-4">
          <div className="mb-2 flex items-center gap-2 text-[11px] text-[#8c8d86]">
            <Mail size={14} /> Emails Tracked
          </div>
          <p className="font-display text-2xl font-bold text-[#efefe9]">{totalEmails}</p>
        </div>
      </div>

      <div className="grid items-start gap-5 lg:grid-cols-[1.15fr_1fr]">
        {/* Users Directory */}
        <section className="rounded-2xl border border-line bg-[#141512] p-4 sm:p-5">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-[#ecece5]">All Users ({filteredUsers.length})</h2>
              <p className="text-[11px] text-[#7c7d75]">Click a user card to filter activity · edit role, password, or remove access inline</p>
            </div>
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search name, email, or action..."
              className="w-full rounded-lg border border-line bg-[#191a17] px-3 py-1.5 text-xs text-[#ecece5] outline-none placeholder:text-[#666760] focus:border-lime/40 sm:w-56"
            />
          </div>

          {loading ? (
            <p className="py-10 text-center text-xs text-[#808179]">Loading users...</p>
          ) : filteredUsers.length === 0 ? (
            <p className="py-10 text-center text-xs text-[#808179]">No users matched your filter.</p>
          ) : (
            <div className="space-y-2.5">
              {filteredUsers.map((u) => {
                const isSelected = selectedEmail === u.email
                const isSelf = currentUser?.email?.toLowerCase() === u.email?.toLowerCase()
                return (
                  <div
                    key={u.email}
                    onClick={() => setSelectedEmail(isSelected ? '' : u.email)}
                    className={`cursor-pointer rounded-xl border p-3.5 transition ${
                      isSelected
                        ? 'border-lime/50 bg-lime/[.06]'
                        : 'border-line bg-[#171815] hover:border-[#4b4c42] hover:bg-[#1a1b18]'
                    }`}
                  >
                    <div className="flex items-start gap-3">
                      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-lime text-xs font-extrabold text-[#161712]">
                        {u.avatar || u.name?.[0]?.toUpperCase() || 'U'}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex min-w-0 items-center gap-2">
                            <span className="truncate text-xs font-semibold text-[#f0f0ea]">{u.name}</span>
                            {u.has_github_token && (
                              <span className="inline-flex items-center gap-1 rounded border border-lime/25 bg-lime/10 px-1.5 py-0.5 text-[9px] text-lime">
                                <Key size={9} /> GitHub Connected
                              </span>
                            )}
                            <span className="rounded border border-line/70 px-1.5 py-0.5 text-[9px] text-[#8d8e86]">
                              {u.auth_provider || 'password'}
                            </span>
                          </div>
                          <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${statusPillClass(u.status)}`}>
                            {u.status || 'idle'}
                          </span>
                        </div>
                        <p className="mt-0.5 truncate font-mono text-[10px] text-[#85867f]">{u.email}</p>
                        <div className="mt-2 rounded-lg border border-line/60 bg-[#121310] px-2.5 py-2 text-[11px] text-[#d5d6ce]">
                          {u.current_activity ? (
                            <div className="flex items-start justify-between gap-2">
                              <span className="line-clamp-2">{u.current_activity.summary}</span>
                              <span className="shrink-0 font-mono text-[9px] text-[#85867f]">
                                {formatRelTime(u.current_activity.timestamp)}
                              </span>
                            </div>
                          ) : (
                            <span className="text-[#6d6e66]">No actions recorded yet</span>
                          )}
                        </div>
                        <div
                          className="mt-2.5 flex flex-wrap items-center justify-between gap-2"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <div className="flex flex-wrap gap-3 text-[10px] text-[#888981]">
                            <span>Actions: <strong className="text-[#d6d7cf]">{u.stats?.total_actions ?? 0}</strong></span>
                            <span>Workflows: <strong className="text-[#d6d7cf]">{u.stats?.workflows ?? 0}</strong></span>
                            <span>Emails: <strong className="text-[#d6d7cf]">{u.stats?.emails ?? 0}</strong></span>
                            <span>Chats: <strong className="text-[#d6d7cf]">{u.stats?.agent_chats ?? 0}</strong></span>
                          </div>
                          <div className="flex items-center gap-1.5">
                            <select
                              value={u.role}
                              disabled={busyAction}
                              onChange={(e) => handleRoleChange(u.email, e.target.value)}
                              className="rounded border border-line bg-[#11120f] px-2 py-1 text-[10px] font-semibold uppercase text-[#d8d9d1] outline-none focus:border-lime/50"
                            >
                              <option value="admin">admin</option>
                              <option value="operator">operator</option>
                              <option value="user">user</option>
                            </select>
                            <button
                              type="button"
                              onClick={() => { setResetEmail(u.email); setResetPassword('') }}
                              className="rounded border border-line bg-[#11120f] px-2 py-1 text-[10px] text-[#b8b9b1] hover:border-lime/40 hover:text-white"
                            >
                              Reset PW
                            </button>
                            {!isSelf && (
                              <button
                                type="button"
                                aria-label={`Delete ${u.email}`}
                                onClick={() => handleDeleteUser(u.email)}
                                className="rounded border border-red-500/30 bg-red-950/20 p-1 text-red-300 hover:bg-red-950/40"
                              >
                                <Trash2 size={11} />
                              </button>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </section>

        {/* Live Activity Feed */}
        <section className="rounded-2xl border border-line bg-[#141512] p-4 sm:p-5">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h2 className="flex items-center gap-2 text-sm font-semibold text-[#ecece5]">
                <Activity size={15} className="text-lime" />
                Live Activity Stream {selectedEmail ? `(${selectedEmail})` : ''}
              </h2>
              <p className="text-[11px] text-[#7c7d75]">Auto-refreshes every 5 seconds</p>
            </div>
            <span className="font-mono text-[10px] text-[#7a7b73]">{events.length} events</span>
          </div>

          {events.length === 0 ? (
            <p className="py-10 text-center text-xs text-[#808179]">No activity events recorded yet.</p>
          ) : (
            <div className="max-h-[620px] space-y-2 overflow-y-auto pr-1">
              {events.map((ev) => (
                <div
                  key={ev.id}
                  className="rounded-xl border border-line/70 bg-[#171815] p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-[#efefea]">{ev.user_name || ev.user_email}</span>
                      <span className="font-mono text-[10px] text-[#808178]">{ev.user_email}</span>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="rounded border border-line px-1.5 py-0.5 font-mono text-[9px] text-[#bbb]">
                        {ev.action}
                      </span>
                      <StatusBadge status={String(ev.status || 'INFO').toUpperCase()} />
                    </div>
                  </div>
                  <p className="mt-1.5 text-[11px] leading-relaxed text-[#d3d4cc]">{ev.summary}</p>
                  <p className="mt-1 flex items-center gap-1 font-mono text-[9px] text-[#777870]">
                    <Clock3 size={10} /> {new Date(ev.timestamp).toLocaleString()}
                  </p>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
