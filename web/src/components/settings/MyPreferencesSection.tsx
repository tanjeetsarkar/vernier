import { useEffect, useState } from 'react'

import { api } from '../../api/client'
import type {
  ExportFormat,
  ModelCatalogItem,
  MySettingsResponse,
  ThemePreference,
} from '../../api/settingsTypes'
import type { Theme } from '../../lib/useTheme'

interface Props {
  theme: Theme
  onToggleTheme: () => void
  onSetTheme?: (next: Theme) => void
}

function fmtTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`
  return String(n)
}

export function MyPreferencesSection({ theme, onToggleTheme, onSetTheme }: Props) {
  const [data, setData] = useState<MySettingsResponse | null>(null)
  const [models, setModels] = useState<ModelCatalogItem[]>([])
  const [defaultModel, setDefaultModel] = useState<string>('')
  const [exportFormat, setExportFormat] = useState<ExportFormat>('pdf')
  const [includeAppendix, setIncludeAppendix] = useState(true)
  const [notifications, setNotifications] = useState(true)
  const [prefTheme, setPrefTheme] = useState<ThemePreference>(theme)
  const [userMemory, setUserMemory] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [savedMsg, setSavedMsg] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    Promise.all([api.mySettings(), api.availableModels()]).then(
      ([me, avail]) => {
        if (!live) return
        setData(me)
        setModels(avail)
        setDefaultModel(me.default_model_id ?? me.preferences.default_model_id ?? '')
        setExportFormat(me.preferences.default_export_format)
        setIncludeAppendix(me.preferences.include_fact_check_appendix)
        setNotifications(me.preferences.notifications_enabled)
        setPrefTheme(me.preferences.theme)
        setUserMemory(me.user_memory)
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

  const charLimit = data?.user_memory_char_limit ?? 1375

  const handleSave = async () => {
    setSaving(true)
    setError(null)
    setSavedMsg(null)
    try {
      const updated = await api.updateMySettings({
        preferences: {
          theme: prefTheme,
          default_model_id: defaultModel || null,
          default_export_format: exportFormat,
          include_fact_check_appendix: includeAppendix,
          notifications_enabled: notifications,
        },
        default_model_id: defaultModel || null,
        update_default_model: true,
        user_memory: userMemory,
      })
      setData(updated)
      if (onSetTheme) {
        if (prefTheme === 'dark' || prefTheme === 'light') {
          onSetTheme(prefTheme)
        } else if (typeof window !== 'undefined' && window.matchMedia) {
          onSetTheme(window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
        }
      }
      setSavedMsg('Preferences saved.')
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <p className="text-xs text-ink-muted">Loading your preferences…</p>

  const budget = data?.budget

  return (
    <div className="max-w-2xl space-y-5 text-xs" data-testid="settings-my-preferences">
      <div>
        <h2 className="text-base font-semibold text-ink">My Preferences</h2>
        <p className="mt-0.5 text-ink-muted">
          Personal appearance, default model, export defaults, and bounded memory (USER.md).
        </p>
      </div>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
          {error}
        </p>
      )}
      {savedMsg && (
        <p className="rounded-[var(--radius-control)] bg-ok-soft px-3 py-2 text-ok">{savedMsg}</p>
      )}

      {budget && (
        <section className="space-y-2 rounded-[var(--radius-card)] border border-border bg-surface p-4">
          <div className="flex items-center justify-between">
            <h3 className="font-semibold text-ink">Monthly Usage ({budget.month})</h3>
            <span
              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                budget.exceeded
                  ? 'bg-danger-soft text-danger'
                  : budget.warn
                    ? 'bg-warn-soft text-warn'
                    : 'bg-surface-subtle text-ink-muted'
              }`}
            >
              {budget.exceeded ? 'Limit reached' : budget.warn ? 'Approaching limit' : 'Healthy'}
            </span>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <div className="flex justify-between text-[11px] text-ink-muted">
                <span>Tokens</span>
                <span className="font-mono">
                  {fmtTokens(budget.tokens_used)}
                  {budget.monthly_token_limit > 0
                    ? ` / ${fmtTokens(budget.monthly_token_limit)}`
                    : ' (unlimited)'}
                </span>
              </div>
              {budget.monthly_token_limit > 0 && (
                <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
                  <div
                    className={`h-full rounded-full ${
                      budget.token_percent_used >= 100
                        ? 'bg-danger'
                        : budget.token_percent_used >= budget.warn_at_percent
                          ? 'bg-warn'
                          : 'bg-brand'
                    }`}
                    style={{ width: `${Math.min(100, budget.token_percent_used)}%` }}
                  />
                </div>
              )}
            </div>
            <div>
              <div className="flex justify-between text-[11px] text-ink-muted">
                <span>Estimated USD</span>
                <span className="font-mono">
                  ${budget.usd_used.toFixed(2)}
                  {budget.monthly_usd_limit > 0
                    ? ` / $${budget.monthly_usd_limit.toFixed(2)}`
                    : ' (unlimited)'}
                </span>
              </div>
              {budget.monthly_usd_limit > 0 && (
                <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
                  <div
                    className={`h-full rounded-full ${
                      budget.usd_percent_used >= 100
                        ? 'bg-danger'
                        : budget.usd_percent_used >= budget.warn_at_percent
                          ? 'bg-warn'
                          : 'bg-brand'
                    }`}
                    style={{ width: `${Math.min(100, budget.usd_percent_used)}%` }}
                  />
                </div>
              )}
            </div>
          </div>
        </section>
      )}

      <section className="space-y-3 rounded-[var(--radius-card)] border border-border bg-surface p-4">
        <div className="flex items-center justify-between">
          <div>
            <div className="font-semibold text-ink">Active Theme</div>
            <div className="text-[11px] text-ink-subtle">Current browser theme: {theme}</div>
          </div>
          <button
            type="button"
            onClick={onToggleTheme}
            className="rounded-[var(--radius-control)] border border-border bg-surface-subtle px-3 py-1.5 font-medium text-ink hover:border-brand"
          >
            Toggle Light / Dark
          </button>
        </div>

        <label className="block space-y-1">
          <span className="font-medium text-ink">Saved theme preference</span>
          <select
            value={prefTheme}
            onChange={(e) => setPrefTheme(e.target.value as ThemePreference)}
            className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
          >
            <option value="system">System</option>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
        </label>

        <label className="block space-y-1">
          <span className="font-medium text-ink">Default model</span>
          <select
            value={defaultModel}
            data-testid="pref-default-model"
            onChange={(e) => setDefaultModel(e.target.value)}
            className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
          >
            <option value="">Use workspace default</option>
            {models.map((m) => (
              <option key={m.model_id} value={m.model_id}>
                {m.display_name} ({m.tier.replace('_', ' ')})
              </option>
            ))}
          </select>
        </label>

        <label className="block space-y-1">
          <span className="font-medium text-ink">Default export format</span>
          <select
            value={exportFormat}
            onChange={(e) => setExportFormat(e.target.value as ExportFormat)}
            className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
          >
            <option value="pdf">PDF</option>
            <option value="docx">DOCX</option>
            <option value="markdown">Markdown</option>
            <option value="html">HTML</option>
          </select>
        </label>

        <label className="flex cursor-pointer items-center gap-2 text-ink-muted">
          <input
            type="checkbox"
            checked={includeAppendix}
            onChange={(e) => setIncludeAppendix(e.target.checked)}
            className="accent-brand"
          />
          Include Fact-Check Appendix by default on exports
        </label>

        <label className="flex cursor-pointer items-center gap-2 text-ink-muted">
          <input
            type="checkbox"
            checked={notifications}
            onChange={(e) => setNotifications(e.target.checked)}
            className="accent-brand"
          />
          Enable monitor &amp; review queue notifications
        </label>
      </section>

      <section className="space-y-2 rounded-[var(--radius-card)] border border-border bg-surface p-4">
        <div className="flex items-center justify-between">
          <label htmlFor="user-memory-textarea" className="font-semibold text-ink">
            My Memory (USER.md)
          </label>
          <span
            data-testid="user-memory-count"
            className={`font-mono text-[11px] ${
              userMemory.length > charLimit ? 'text-danger' : 'text-ink-subtle'
            }`}
          >
            {userMemory.length} / {charLimit}
          </span>
        </div>
        <p className="text-[11px] text-ink-subtle">
          Concise preferences injected into your research runs (role, citation style, focus areas).
        </p>
        <textarea
          id="user-memory-textarea"
          rows={5}
          maxLength={charLimit}
          value={userMemory}
          onChange={(e) => setUserMemory(e.target.value)}
          placeholder="e.g. Investigative reporter covering municipal procurement. Prefer concise tables and direct page citations."
          className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-2 font-mono text-xs text-ink focus:border-brand focus:outline-none"
        />
      </section>

      <div>
        <button
          type="button"
          data-testid="save-preferences-btn"
          disabled={saving}
          onClick={() => void handleSave()}
          className="rounded-[var(--radius-control)] bg-brand px-4 py-2 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
        >
          {saving ? 'Saving…' : 'Save Preferences'}
        </button>
      </div>
    </div>
  )
}
