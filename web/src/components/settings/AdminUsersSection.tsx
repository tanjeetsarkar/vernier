import { useCallback, useEffect, useState } from 'react'

import { api } from '../../api/client'
import type { AdminUser } from '../../api/settingsTypes'
import type { Role } from '../../api/types'

function fmtTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`
  return String(n)
}

export function AdminUsersSection() {
  const [users, setUsers] = useState<AdminUser[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState<Role>('analyst')
  const [tokLimit, setTokLimit] = useState('')
  const [usdLimit, setUsdLimit] = useState('')
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<AdminUser | null>(null)
  const [editTok, setEditTok] = useState('')
  const [editUsd, setEditUsd] = useState('')
  const [editPw, setEditPw] = useState('')
  const [editRole, setEditRole] = useState<Role>('analyst')

  const refresh = useCallback(() => {
    api.adminUsers().then(
      (list) => {
        setUsers(list)
        setError(null)
        setLoading(false)
      },
      (e: unknown) => {
        setError(e instanceof Error ? e.message : String(e))
        setLoading(false)
      },
    )
  }, [])

  useEffect(refresh, [refresh])

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    setCreating(true)
    setError(null)
    try {
      await api.createAdminUser({
        email: email.trim(),
        password,
        role,
        monthly_token_limit: tokLimit.trim() ? Number(tokLimit) : null,
        monthly_usd_limit: usdLimit.trim() ? Number(usdLimit) : null,
      })
      setEmail('')
      setPassword('')
      setTokLimit('')
      setUsdLimit('')
      refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setCreating(false)
    }
  }

  const toggleDisabled = async (u: AdminUser) => {
    setError(null)
    try {
      await api.updateAdminUser(u.user_id, { disabled: !u.disabled })
      refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  const openEdit = (u: AdminUser) => {
    setEditing(u)
    setEditRole(u.role)
    setEditTok(u.monthly_token_limit === null ? '' : String(u.monthly_token_limit))
    setEditUsd(u.monthly_usd_limit === null ? '' : String(u.monthly_usd_limit))
    setEditPw('')
  }

  const saveEdit = async () => {
    if (!editing) return
    setError(null)
    try {
      await api.updateAdminUser(editing.user_id, {
        role: editRole,
        monthly_token_limit: editTok.trim() === '' ? null : Number(editTok),
        monthly_usd_limit: editUsd.trim() === '' ? null : Number(editUsd),
        ...(editPw.trim() ? { new_password: editPw } : {}),
      })
      setEditing(null)
      refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  return (
    <div className="max-w-4xl space-y-5 text-xs" data-testid="settings-admin-users">
      <div>
        <h2 className="text-base font-semibold text-ink">Users, Roles &amp; Quotas</h2>
        <p className="mt-0.5 text-ink-muted">
          Create local users, assign roles, lock/unlock accounts, reset passwords, and set per-user monthly token or USD caps.
        </p>
      </div>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
          {error}
        </p>
      )}

      <form
        onSubmit={(e) => void handleCreate(e)}
        className="grid gap-2.5 rounded-[var(--radius-card)] border border-border bg-surface p-4 sm:grid-cols-6"
        data-testid="create-user-form"
      >
        <input
          type="email"
          required
          placeholder="user@company.com"
          data-testid="create-user-email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          className="rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink sm:col-span-2"
        />
        <input
          type="password"
          required
          minLength={8}
          placeholder="Password (min 8)"
          data-testid="create-user-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          className="rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
        />
        <select
          value={role}
          data-testid="create-user-role"
          onChange={(e) => setRole(e.target.value as Role)}
          className="rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1.5 text-ink"
        >
          <option value="viewer">viewer</option>
          <option value="analyst">analyst</option>
          <option value="approver">approver</option>
          <option value="admin">admin</option>
        </select>
        <input
          type="number"
          min={0}
          placeholder="Tokens (default)"
          value={tokLimit}
          onChange={(e) => setTokLimit(e.target.value)}
          className="rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1.5 font-mono text-ink"
        />
        <div className="flex gap-1.5">
          <input
            type="number"
            min={0}
            step="0.5"
            placeholder="USD"
            value={usdLimit}
            onChange={(e) => setUsdLimit(e.target.value)}
            className="min-w-0 flex-1 rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1.5 font-mono text-ink"
          />
          <button
            type="submit"
            data-testid="create-user-submit"
            disabled={creating}
            className="shrink-0 rounded-[var(--radius-control)] bg-brand px-3 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
          >
            Add
          </button>
        </div>
      </form>

      {loading ? (
        <p className="text-ink-muted">Loading users…</p>
      ) : (
        <div className="overflow-x-auto rounded-[var(--radius-card)] border border-border bg-surface">
          <table className="w-full text-left">
            <thead className="border-b border-border bg-surface-subtle text-[11px] text-ink-subtle">
              <tr>
                <th className="px-3 py-2 font-medium">User</th>
                <th className="px-3 py-2 font-medium">Role</th>
                <th className="px-3 py-2 font-medium">Status</th>
                <th className="px-3 py-2 font-medium">MTD Usage</th>
                <th className="px-3 py-2 font-medium">Token Cap</th>
                <th className="px-3 py-2 font-medium">USD Cap</th>
                <th className="px-3 py-2 font-medium text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {users.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-3 py-4 text-center text-ink-subtle">
                    No local user accounts created yet.
                  </td>
                </tr>
              ) : (
                users.map((u) => (
                  <tr key={u.user_id} data-testid={`user-row-${u.email}`}>
                    <td className="px-3 py-2 font-medium text-ink">{u.email}</td>
                    <td className="px-3 py-2 capitalize text-ink-muted">{u.role}</td>
                    <td className="px-3 py-2">
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                          u.disabled ? 'bg-danger-soft text-danger' : 'bg-ok-soft text-ok'
                        }`}
                      >
                        {u.disabled ? 'Locked' : 'Active'}
                      </span>
                    </td>
                    <td className="px-3 py-2 font-mono text-ink-muted">
                      {fmtTokens(u.tokens_used_mtd)} · ${u.usd_used_mtd.toFixed(2)}
                    </td>
                    <td className="px-3 py-2 font-mono text-ink-muted">
                      {u.monthly_token_limit === null
                        ? `${fmtTokens(u.effective_monthly_token_limit)} (org)`
                        : u.monthly_token_limit === 0
                          ? 'unlimited'
                          : fmtTokens(u.monthly_token_limit)}
                    </td>
                    <td className="px-3 py-2 font-mono text-ink-muted">
                      {u.monthly_usd_limit === null
                        ? `$${u.effective_monthly_usd_limit.toFixed(2)} (org)`
                        : u.monthly_usd_limit === 0
                          ? 'unlimited'
                          : `$${u.monthly_usd_limit.toFixed(2)}`}
                    </td>
                    <td className="px-3 py-2 text-right">
                      <div className="inline-flex gap-1.5">
                        <button
                          type="button"
                          onClick={() => openEdit(u)}
                          className="rounded border border-border px-2 py-1 text-ink hover:border-brand"
                        >
                          Edit
                        </button>
                        <button
                          type="button"
                          onClick={() => void toggleDisabled(u)}
                          className="rounded border border-border px-2 py-1 text-ink-muted hover:border-warn hover:text-warn"
                        >
                          {u.disabled ? 'Unlock' : 'Lock'}
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {editing && (
        <div className="space-y-3 rounded-[var(--radius-card)] border border-brand/40 bg-surface p-4">
          <div className="flex items-center justify-between">
            <h3 className="font-semibold text-ink">Edit {editing.email}</h3>
            <button type="button" onClick={() => setEditing(null)} className="text-ink-subtle hover:text-ink">
              Cancel
            </button>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block space-y-1">
              <span className="text-ink-muted">Role</span>
              <select
                value={editRole}
                onChange={(e) => setEditRole(e.target.value as Role)}
                className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1.5 text-ink"
              >
                <option value="viewer">viewer</option>
                <option value="analyst">analyst</option>
                <option value="approver">approver</option>
                <option value="admin">admin</option>
              </select>
            </label>
            <label className="block space-y-1">
              <span className="text-ink-muted">Reset password (optional, min 8)</span>
              <input
                type="password"
                value={editPw}
                onChange={(e) => setEditPw(e.target.value)}
                placeholder="Leave blank to keep current"
                className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1.5 text-ink"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-ink-muted">Monthly token cap (blank = org default, 0 = unlimited)</span>
              <input
                type="number"
                min={0}
                value={editTok}
                onChange={(e) => setEditTok(e.target.value)}
                className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1.5 font-mono text-ink"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-ink-muted">Monthly USD cap (blank = org default, 0 = unlimited)</span>
              <input
                type="number"
                min={0}
                step="0.5"
                value={editUsd}
                onChange={(e) => setEditUsd(e.target.value)}
                className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1.5 font-mono text-ink"
              />
            </label>
          </div>
          <button
            type="button"
            onClick={() => void saveEdit()}
            className="rounded-[var(--radius-control)] bg-brand px-3 py-1.5 font-medium text-white hover:bg-brand-hover"
          >
            Save User Changes
          </button>
        </div>
      )}
    </div>
  )
}
