import { useCallback, useEffect, useState } from 'react'

import { api } from '../../api/client'
import type {
  LlmProviderPublic,
  ModelCatalogItem,
  ModelCatalogTier,
  ProviderKind,
  ProviderTestResult,
} from '../../api/settingsTypes'

const EMPTY_MODEL: ModelCatalogItem = {
  model_id: '',
  provider_id: '',
  display_name: '',
  tier: 'deep_research',
  context_window: 128000,
  input_cost_per_1m_usd: 0,
  output_cost_per_1m_usd: 0,
  user_selectable: true,
  supports_vision: false,
}

export function AdminProvidersSection() {
  const [providers, setProviders] = useState<LlmProviderPublic[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [tests, setTests] = useState<Record<string, ProviderTestResult | 'running'>>({})
  const [editingId, setEditingId] = useState<string | null>(null)
  const [providerId, setProviderId] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [kind, setKind] = useState<ProviderKind>('openai_compat')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [models, setModels] = useState<ModelCatalogItem[]>([{ ...EMPTY_MODEL }])
  const [saving, setSaving] = useState(false)

  const refresh = useCallback(() => {
    api.adminProviders().then(
      (list) => {
        setProviders(list)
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

  const resetForm = () => {
    setEditingId(null)
    setProviderId('')
    setDisplayName('')
    setKind('openai_compat')
    setBaseUrl('')
    setApiKey('')
    setEnabled(true)
    setModels([{ ...EMPTY_MODEL }])
  }

  const startEdit = (p: LlmProviderPublic) => {
    setEditingId(p.provider_id)
    setProviderId(p.provider_id)
    setDisplayName(p.display_name)
    setKind(p.kind)
    setBaseUrl(p.base_url ?? '')
    setApiKey('')
    setEnabled(p.enabled)
    setModels(p.models.length ? p.models : [{ ...EMPTY_MODEL, provider_id: p.provider_id }])
  }

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault()
    setSaving(true)
    setError(null)
    const cleanModels = models
      .filter((m) => m.model_id.trim())
      .map((m) => ({
        ...m,
        model_id: m.model_id.trim(),
        provider_id: providerId.trim(),
        display_name: m.display_name.trim() || m.model_id.trim(),
      }))
    try {
      const payload = {
        provider_id: providerId.trim(),
        display_name: displayName.trim(),
        kind,
        base_url: baseUrl.trim() || null,
        api_key: apiKey.trim() ? apiKey.trim() : null,
        models: cleanModels,
        enabled,
      }
      if (editingId) await api.updateAdminProvider(editingId, payload)
      else await api.createAdminProvider(payload)
      resetForm()
      refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  const handleTest = async (id: string) => {
    setTests((prev) => ({ ...prev, [id]: 'running' }))
    try {
      const res = await api.testAdminProvider(id)
      setTests((prev) => ({ ...prev, [id]: res }))
    } catch (err) {
      setTests((prev) => ({
        ...prev,
        [id]: { ok: false, latency_ms: 0, model_count: 0, error: err instanceof Error ? err.message : String(err) },
      }))
    }
  }

  const handleDelete = async (id: string) => {
    setError(null)
    try {
      await api.deleteAdminProvider(id)
      refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  return (
    <div className="max-w-4xl space-y-5 text-xs" data-testid="settings-admin-providers">
      <div>
        <h2 className="text-base font-semibold text-ink">Models &amp; Providers</h2>
        <p className="mt-0.5 text-ink-muted">
          API keys are Fernet-encrypted in Core only (requires <code className="font-mono">OMNI_BI_MASTER_KEY</code>) and never returned to browsers or Harness pods.
        </p>
      </div>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
          {error}
        </p>
      )}

      {loading ? (
        <p className="text-ink-muted">Loading providers…</p>
      ) : (
        <div className="space-y-2.5">
          {providers.length === 0 ? (
            <p className="rounded-[var(--radius-card)] border border-dashed border-border px-4 py-5 text-center text-ink-subtle">
              No DB providers configured yet. Users see the active environment model fallback until you add one below.
            </p>
          ) : (
            providers.map((p) => {
              const t = tests[p.provider_id]
              return (
                <div
                  key={p.provider_id}
                  data-testid={`provider-card-${p.provider_id}`}
                  className="space-y-2 rounded-[var(--radius-card)] border border-border bg-surface p-3.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <span className="font-semibold text-ink">{p.display_name}</span>
                      <span className="ml-2 rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px] text-ink-muted">
                        {p.kind}
                      </span>
                      <span className="ml-1.5 text-[11px] text-ink-subtle">
                        {p.has_api_key ? `Key ${p.api_key_hint ?? 'configured'}` : 'No key'}
                      </span>
                      {!p.enabled && (
                        <span className="ml-1.5 rounded bg-warn-soft px-1.5 py-0.5 text-[10px] text-warn">
                          disabled
                        </span>
                      )}
                    </div>
                    <div className="flex gap-1.5">
                      <button
                        type="button"
                        data-testid={`test-provider-${p.provider_id}`}
                        onClick={() => void handleTest(p.provider_id)}
                        disabled={t === 'running'}
                        className="rounded border border-border px-2 py-1 text-ink hover:border-brand disabled:opacity-50"
                      >
                        {t === 'running' ? 'Testing…' : 'Test Connection'}
                      </button>
                      <button
                        type="button"
                        onClick={() => startEdit(p)}
                        className="rounded border border-border px-2 py-1 text-ink hover:border-brand"
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleDelete(p.provider_id)}
                        className="rounded border border-border px-2 py-1 text-danger hover:border-danger"
                      >
                        Delete
                      </button>
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-1.5 text-[11px] text-ink-muted">
                    {p.models.map((m) => (
                      <span key={m.model_id} className="rounded-full bg-surface-subtle px-2 py-0.5 font-mono">
                        {m.model_id} · {m.tier}
                      </span>
                    ))}
                  </div>
                  {t && t !== 'running' && (
                    <div
                      className={`rounded px-2.5 py-1 text-[11px] ${
                        t.ok ? 'bg-ok-soft text-ok' : 'bg-danger-soft text-danger'
                      }`}
                    >
                      {t.ok
                        ? `Connected in ${t.latency_ms}ms (${t.model_count} models reported)`
                        : `Failed: ${t.error}`}
                    </div>
                  )}
                </div>
              )
            })
          )}
        </div>
      )}

      <form
        onSubmit={(e) => void handleSave(e)}
        className="space-y-3 rounded-[var(--radius-card)] border border-border bg-surface p-4"
        data-testid="provider-form"
      >
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-ink">{editingId ? `Edit ${editingId}` : 'Add Provider'}</h3>
          {editingId && (
            <button type="button" onClick={resetForm} className="text-ink-subtle hover:text-ink">
              Cancel edit
            </button>
          )}
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block space-y-1">
            <span className="text-ink-muted">Provider ID</span>
            <input
              required
              pattern="[a-z0-9][a-z0-9_-]{0,63}"
              disabled={Boolean(editingId)}
              placeholder="openrouter"
              value={providerId}
              onChange={(e) => setProviderId(e.target.value)}
              className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 font-mono text-ink disabled:opacity-60"
            />
          </label>
          <label className="block space-y-1">
            <span className="text-ink-muted">Display Name</span>
            <input
              required
              placeholder="OpenRouter"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
            />
          </label>
          <label className="block space-y-1">
            <span className="text-ink-muted">Kind</span>
            <select
              value={kind}
              onChange={(e) => setKind(e.target.value as ProviderKind)}
              className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1.5 text-ink"
            >
              <option value="openai">openai</option>
              <option value="anthropic">anthropic</option>
              <option value="gemini">gemini</option>
              <option value="openrouter">openrouter</option>
              <option value="azure">azure</option>
              <option value="openai_compat">openai_compat</option>
            </select>
          </label>
          <label className="block space-y-1">
            <span className="text-ink-muted">Base URL (optional for standard cloud APIs)</span>
            <input
              placeholder="https://api.openai.com/v1"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 font-mono text-ink"
            />
          </label>
          <label className="block space-y-1 sm:col-span-2">
            <span className="text-ink-muted">
              API Key {editingId ? '(leave blank to keep existing encrypted key)' : '(encrypted at rest)'}
            </span>
            <input
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="sk-..."
              className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 font-mono text-ink"
            />
          </label>
        </div>

        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <span className="font-medium text-ink">Allowlisted Models</span>
            <button
              type="button"
              onClick={() => setModels((prev) => [...prev, { ...EMPTY_MODEL, provider_id: providerId }])}
              className="text-brand hover:underline"
            >
              + Add model
            </button>
          </div>
          {models.map((m, i) => (
            <div key={i} className="grid gap-2 sm:grid-cols-6">
              <input
                placeholder="model_id"
                value={m.model_id}
                onChange={(e) =>
                  setModels((prev) => prev.map((x, idx) => (idx === i ? { ...x, model_id: e.target.value } : x)))
                }
                className="rounded border border-border bg-canvas px-2 py-1 font-mono text-ink sm:col-span-2"
              />
              <input
                placeholder="Display name"
                value={m.display_name}
                onChange={(e) =>
                  setModels((prev) => prev.map((x, idx) => (idx === i ? { ...x, display_name: e.target.value } : x)))
                }
                className="rounded border border-border bg-canvas px-2 py-1 text-ink"
              />
              <select
                value={m.tier}
                onChange={(e) =>
                  setModels((prev) =>
                    prev.map((x, idx) => (idx === i ? { ...x, tier: e.target.value as ModelCatalogTier } : x)),
                  )
                }
                className="rounded border border-border bg-canvas px-2 py-1 text-ink"
              >
                <option value="fast">fast</option>
                <option value="deep_research">deep_research</option>
                <option value="reasoning">reasoning</option>
                <option value="embedding">embedding</option>
              </select>
              <input
                type="number"
                min={0}
                step="0.01"
                placeholder="$/1M in"
                value={m.input_cost_per_1m_usd}
                onChange={(e) =>
                  setModels((prev) =>
                    prev.map((x, idx) => (idx === i ? { ...x, input_cost_per_1m_usd: Number(e.target.value) } : x)),
                  )
                }
                className="rounded border border-border bg-canvas px-2 py-1 font-mono text-ink"
              />
              <input
                type="number"
                min={0}
                step="0.01"
                placeholder="$/1M out"
                value={m.output_cost_per_1m_usd}
                onChange={(e) =>
                  setModels((prev) =>
                    prev.map((x, idx) => (idx === i ? { ...x, output_cost_per_1m_usd: Number(e.target.value) } : x)),
                  )
                }
                className="rounded border border-border bg-canvas px-2 py-1 font-mono text-ink"
              />
            </div>
          ))}
        </div>

        <label className="flex cursor-pointer items-center gap-2 text-ink-muted">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => setEnabled(e.target.checked)}
            className="accent-brand"
          />
          Enabled
        </label>

        <button
          type="submit"
          disabled={saving}
          className="rounded-[var(--radius-control)] bg-brand px-4 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
        >
          {saving ? 'Saving…' : editingId ? 'Update Provider' : 'Save Provider'}
        </button>
      </form>
    </div>
  )
}
