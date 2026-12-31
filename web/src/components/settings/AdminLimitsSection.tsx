import { useEffect, useState } from 'react'

import { api } from '../../api/client'
import type { RuntimeLimitsConfig } from '../../api/settingsTypes'

type LimitKey = keyof RuntimeLimitsConfig

interface FieldSpec {
  key: Exclude<LimitKey, 'allow_user_model_override'>
  label: string
  hint: string
  min: number
  max: number
  step?: number
  group: 'Agent Loop' | 'Timeouts & Reports' | 'Monthly Budgets'
}

const FIELDS: FieldSpec[] = [
  { key: 'max_steps', label: 'Max steps per run', hint: 'Tool-loop iterations (3–100)', min: 3, max: 100, group: 'Agent Loop' },
  { key: 'max_tool_calls', label: 'Max tool calls per run', hint: 'Total calls (5–200)', min: 5, max: 200, group: 'Agent Loop' },
  { key: 'max_tokens_per_run', label: 'Max tokens per run', hint: '4,000–2,000,000', min: 4000, max: 2000000, step: 1000, group: 'Agent Loop' },
  { key: 'wall_clock_seconds', label: 'Run wall-clock limit (s)', hint: '30–3,600s', min: 30, max: 3600, group: 'Timeouts & Reports' },
  { key: 'llm_timeout_seconds', label: 'LLM call timeout (s)', hint: '10–600s', min: 10, max: 600, group: 'Timeouts & Reports' },
  { key: 'sandbox_timeout_seconds', label: 'Sandbox exec timeout (s)', hint: '5–300s', min: 5, max: 300, group: 'Timeouts & Reports' },
  { key: 'max_report_slots', label: 'Max Living Brief sections', hint: '4–20 canonical slots', min: 4, max: 20, group: 'Timeouts & Reports' },
  { key: 'default_org_monthly_tokens', label: 'Default org/project monthly tokens', hint: '0 = unlimited', min: 0, max: 1000000000, step: 100000, group: 'Monthly Budgets' },
  { key: 'default_user_monthly_tokens', label: 'Default per-user monthly tokens', hint: '0 = unlimited', min: 0, max: 500000000, step: 50000, group: 'Monthly Budgets' },
  { key: 'default_user_monthly_usd', label: 'Default per-user monthly USD cap', hint: '0 = unlimited', min: 0, max: 100000, step: 1, group: 'Monthly Budgets' },
  { key: 'warn_at_percent', label: 'Budget warning threshold (%)', hint: '50–99%', min: 50, max: 99, group: 'Monthly Budgets' },
]

const GROUPS = ['Agent Loop', 'Timeouts & Reports', 'Monthly Budgets'] as const

export function AdminLimitsSection() {
  const [form, setForm] = useState<RuntimeLimitsConfig | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    api.adminLimits().then(
      (cfg) => {
        if (!live) return
        setForm(cfg)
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

  const updateField = (key: Exclude<LimitKey, 'allow_user_model_override'>, raw: string) => {
    if (!form) return
    const parsed = key === 'default_user_monthly_usd' ? Number(raw) : Math.round(Number(raw))
    if (Number.isNaN(parsed)) return
    setForm({ ...form, [key]: parsed })
  }

  const handleSave = async () => {
    if (!form) return
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const saved = await api.updateAdminLimits(form)
      setForm(saved)
      setNotice('Limits saved and propagated live to all Core and Harness replicas (no restart required).')
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  if (loading || !form) {
    return (
      <div className="space-y-2 text-xs">
        {error ? (
          <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
            {error}
          </p>
        ) : (
          <p className="text-ink-muted">Loading runtime limits…</p>
        )}
      </div>
    )
  }

  return (
    <div className="max-w-3xl space-y-5 text-xs" data-testid="settings-admin-limits">
      <div>
        <h2 className="text-base font-semibold text-ink">Limits, Timeouts &amp; Budgets</h2>
        <p className="mt-0.5 text-ink-muted">
          Configured exclusively here (stored in DB, never YAML). Changes broadcast over Redis Pub/Sub and apply to the next run in under 2 seconds.
        </p>
      </div>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
          {error}
        </p>
      )}
      {notice && (
        <p data-testid="limits-saved-banner" className="rounded-[var(--radius-control)] bg-ok-soft px-3 py-2 text-ok">
          {notice}
        </p>
      )}

      {GROUPS.map((group) => (
        <section key={group} className="space-y-3 rounded-[var(--radius-card)] border border-border bg-surface p-4">
          <h3 className="font-semibold text-ink">{group}</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            {FIELDS.filter((f) => f.group === group).map((f) => (
              <label key={f.key} className="block space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-ink">{f.label}</span>
                  <span className="text-[11px] text-ink-subtle">{f.hint}</span>
                </div>
                <input
                  type="number"
                  data-testid={`limit-input-${f.key}`}
                  min={f.min}
                  max={f.max}
                  step={f.step ?? 1}
                  value={Number(form[f.key])}
                  onChange={(e) => updateField(f.key, e.target.value)}
                  className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 font-mono text-xs text-ink focus:border-brand focus:outline-none"
                />
              </label>
            ))}
          </div>
        </section>
      ))}

      <section className="rounded-[var(--radius-card)] border border-border bg-surface p-4">
        <label className="flex cursor-pointer items-center gap-2 text-ink">
          <input
            type="checkbox"
            data-testid="limit-toggle-model-override"
            checked={form.allow_user_model_override}
            onChange={(e) => setForm({ ...form, allow_user_model_override: e.target.checked })}
            className="accent-brand"
          />
          <span>Allow non-admin users to override the active model per run</span>
        </label>
      </section>

      <button
        type="button"
        data-testid="save-limits-btn"
        disabled={saving}
        onClick={() => void handleSave()}
        className="rounded-[var(--radius-control)] bg-brand px-4 py-2 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
      >
        {saving ? 'Applying…' : 'Save & Broadcast Live'}
      </button>
    </div>
  )
}
