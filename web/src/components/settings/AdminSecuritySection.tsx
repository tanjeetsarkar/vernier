import { useEffect, useState } from 'react'

import { api } from '../../api/client'
import type { SecuritySettingsConfig } from '../../api/settingsTypes'

function splitLines(raw: string): string[] {
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
}

export function AdminSecuritySection() {
  const [form, setForm] = useState<SecuritySettingsConfig | null>(null)
  const [mcpText, setMcpText] = useState('')
  const [allowText, setAllowText] = useState('')
  const [denyText, setDenyText] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    api.adminSecuritySettings().then(
      (cfg) => {
        if (!live) return
        setForm(cfg)
        setMcpText(cfg.mcp_egress_allowlist.join('\n'))
        setAllowText(cfg.ssrf_custom_allowlist.join('\n'))
        setDenyText(cfg.ssrf_custom_denylist.join('\n'))
        setError(null)
        setLoading(false)
      },
      (e: unknown) => {
        if (!live) return
        setError(e instanceof Error ? e.message : String(e))
        setLoading(false)
      },
    )
    return () => {
      live = false
    }
  }, [])

  const handleSave = async () => {
    if (!form) return
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const saved = await api.updateAdminSecuritySettings({
        ...form,
        mcp_egress_allowlist: splitLines(mcpText),
        ssrf_custom_allowlist: splitLines(allowText),
        ssrf_custom_denylist: splitLines(denyText),
      })
      setForm(saved)
      setNotice('Security policy saved and broadcast to all replicas.')
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  if (loading || !form) {
    return (
      <p className="text-xs text-ink-muted">{error ?? 'Loading security settings…'}</p>
    )
  }

  return (
    <div className="max-w-3xl space-y-5 text-xs" data-testid="settings-admin-security">
      <div>
        <h2 className="text-base font-semibold text-ink">Security, Skills &amp; Egress Policy</h2>
        <p className="mt-0.5 text-ink-muted">
          Control plugin approval gates, HITL requirements, self-learning reflector drafts, and egress rules.
        </p>
      </div>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
          {error}
        </p>
      )}
      {notice && <p className="rounded-[var(--radius-control)] bg-ok-soft px-3 py-2 text-ok">{notice}</p>}

      <section className="space-y-3 rounded-[var(--radius-card)] border border-border bg-surface p-4">
        <label className="flex cursor-pointer items-center gap-2 text-ink">
          <input
            type="checkbox"
            checked={form.plugin_allow_auto_activate_tier_a}
            onChange={(e) => setForm({ ...form, plugin_allow_auto_activate_tier_a: e.target.checked })}
            className="accent-brand"
          />
          Auto-activate Tier A prompt-only skills without admin approval
        </label>
        <label className="flex cursor-pointer items-center gap-2 text-ink">
          <input
            type="checkbox"
            checked={form.require_hitl_for_actions}
            onChange={(e) => setForm({ ...form, require_hitl_for_actions: e.target.checked })}
            className="accent-brand"
          />
          Require explicit human approval (HITL) before side-effecting actions execute
        </label>
        <label className="flex cursor-pointer items-center gap-2 text-ink">
          <input
            type="checkbox"
            checked={form.reflector_enabled}
            onChange={(e) => setForm({ ...form, reflector_enabled: e.target.checked })}
            className="accent-brand"
          />
          Enable Self-Learning Reflector (creates skill drafts only; never auto-activates)
        </label>
      </section>

      <section className="space-y-3 rounded-[var(--radius-card)] border border-border bg-surface p-4">
        <label className="block space-y-1">
          <span className="font-semibold text-ink">MCP Egress Allowlist (one host per line)</span>
          <textarea
            rows={3}
            value={mcpText}
            onChange={(e) => setMcpText(e.target.value)}
            placeholder="api.example.com"
            className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 font-mono text-ink"
          />
        </label>
        <label className="block space-y-1">
          <span className="font-semibold text-ink">SSRF Custom Allowlist (one host/CIDR per line)</span>
          <textarea
            rows={2}
            value={allowText}
            onChange={(e) => setAllowText(e.target.value)}
            className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 font-mono text-ink"
          />
        </label>
        <label className="block space-y-1">
          <span className="font-semibold text-ink">SSRF Custom Denylist (one host/CIDR per line)</span>
          <textarea
            rows={2}
            value={denyText}
            onChange={(e) => setDenyText(e.target.value)}
            className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 font-mono text-ink"
          />
        </label>
      </section>

      <button
        type="button"
        disabled={saving}
        data-testid="save-security-btn"
        onClick={() => void handleSave()}
        className="rounded-[var(--radius-control)] bg-brand px-4 py-2 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
      >
        {saving ? 'Saving…' : 'Save Security Policy'}
      </button>
    </div>
  )
}
