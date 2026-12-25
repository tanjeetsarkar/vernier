import { useEffect, useState, type FormEvent } from 'react'

import { api } from '../api/client'
import type {
  ExtensionsCatalogResponse,
  McpTestResponse,
  ResearchPack,
} from '../api/reportTypes'

const STATUS_DOT: Record<string, string> = {
  ready: 'bg-ok',
  optional: 'bg-accent',
  not_configured: 'bg-ink-subtle',
}

/**
 * Visible, approachable Extensions Catalog (M10.2) with 4 plain-English sections:
 * 1. Research Packs (Domain Blueprints) + Create Custom Pack form
 * 2. Data Connectors
 * 3. External Tools (MCP Servers) + Test & Discover Tools form
 * 4. Actions & Alerts (always human-approval gated)
 */
export function ExtensionsCatalog({
  onPacksChanged,
}: {
  onPacksChanged?: (packs: ResearchPack[]) => void
}) {
  const [catalog, setCatalog] = useState<ExtensionsCatalogResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busyPackId, setBusyPackId] = useState<string | null>(null)

  const [showCustomForm, setShowCustomForm] = useState(false)
  const [packName, setPackName] = useState('')
  const [packKeywords, setPackKeywords] = useState('')
  const [packFacets, setPackFacets] = useState('Overview, Key Metrics, Alternatives, Pros & Cons')
  const [packEntities, setPackEntities] = useState('Subject, Organization, Competitor, Metric, Risk')
  const [customBusy, setCustomBusy] = useState(false)
  const [customError, setCustomError] = useState<string | null>(null)

  const [mcpName, setMcpName] = useState('')
  const [mcpUrl, setMcpUrl] = useState('')
  const [mcpBusy, setMcpBusy] = useState(false)
  const [mcpResult, setMcpResult] = useState<McpTestResponse | null>(null)
  const [mcpError, setMcpError] = useState<string | null>(null)

  const load = () =>
    api.extensions().then(
      (res) => {
        setCatalog(res)
        setError(null)
        onPacksChanged?.(res.research_packs)
      },
      (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
    )

  useEffect(() => {
    void load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const togglePack = async (pack: ResearchPack) => {
    setBusyPackId(pack.pack_id)
    setError(null)
    try {
      const updated = await api.updatePack(pack.pack_id, { enabled: !pack.enabled })
      setCatalog((prev) => {
        if (!prev) return prev
        const nextPacks = prev.research_packs.map((p) =>
          p.pack_id === updated.pack_id ? updated : p,
        )
        onPacksChanged?.(nextPacks)
        return { ...prev, research_packs: nextPacks }
      })
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusyPackId(null)
    }
  }

  const createCustomPack = async (e: FormEvent) => {
    e.preventDefault()
    setCustomBusy(true)
    setCustomError(null)
    try {
      const splitList = (raw: string) =>
        raw
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean)
      const created = await api.createCustomPack({
        name: packName.trim(),
        trigger_keywords: splitList(packKeywords),
        default_facets: splitList(packFacets),
        entity_types: splitList(packEntities),
      })
      setCatalog((prev) => {
        if (!prev) return prev
        const nextPacks = [...prev.research_packs, created]
        onPacksChanged?.(nextPacks)
        return { ...prev, research_packs: nextPacks }
      })
      setPackName('')
      setPackKeywords('')
      setShowCustomForm(false)
    } catch (err) {
      setCustomError(err instanceof Error ? err.message : String(err))
    } finally {
      setCustomBusy(false)
    }
  }

  const testMcp = async (e: FormEvent) => {
    e.preventDefault()
    setMcpBusy(true)
    setMcpError(null)
    setMcpResult(null)
    try {
      const res = await api.testMcpServer({ name: mcpName.trim(), url: mcpUrl.trim() })
      setMcpResult(res)
    } catch (err) {
      setMcpError(err instanceof Error ? err.message : String(err))
    } finally {
      setMcpBusy(false)
    }
  }

  if (!catalog) {
    return (
      <div className="p-2 text-sm text-ink-muted" data-testid="extensions-catalog">
        {error ? <p className="text-danger">{error}</p> : 'Loading extensions…'}
      </div>
    )
  }

  return (
    <div className="space-y-6 text-sm" data-testid="extensions-catalog">
      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-xs text-danger">
          {error}
        </p>
      )}

      {/* 1. Research Packs */}
      <section className="space-y-3" data-testid="extensions-section-packs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-ink">Research Packs</h3>
            <p className="text-xs text-ink-muted">
              Domain blueprints that pick research angles and entity types automatically.
            </p>
          </div>
          <button
            type="button"
            data-testid="custom-pack-toggle"
            onClick={() => setShowCustomForm((v) => !v)}
            className="rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs font-medium text-brand hover:border-brand"
          >
            {showCustomForm ? 'Close' : '+ Create Custom Pack'}
          </button>
        </div>

        {showCustomForm && (
          <form
            data-testid="custom-pack-form"
            onSubmit={(e) => void createCustomPack(e)}
            className="space-y-2.5 rounded-[var(--radius-card)] border border-border-strong bg-surface-subtle/50 p-3 text-xs"
          >
            <label className="block">
              <span className="font-medium text-ink">Pack name</span>
              <input
                required
                value={packName}
                onChange={(e) => setPackName(e.target.value)}
                placeholder="e.g. Climate & Energy"
                className="mt-1 block w-full rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 text-ink"
              />
            </label>
            <label className="block">
              <span className="font-medium text-ink">Trigger keywords (comma-separated)</span>
              <input
                value={packKeywords}
                onChange={(e) => setPackKeywords(e.target.value)}
                placeholder="solar, battery storage, grid"
                className="mt-1 block w-full rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 text-ink"
              />
            </label>
            <label className="block">
              <span className="font-medium text-ink">Research angles (comma-separated, up to 6)</span>
              <input
                required
                value={packFacets}
                onChange={(e) => setPackFacets(e.target.value)}
                className="mt-1 block w-full rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 text-ink"
              />
            </label>
            <label className="block">
              <span className="font-medium text-ink">Entity types (comma-separated)</span>
              <input
                required
                value={packEntities}
                onChange={(e) => setPackEntities(e.target.value)}
                className="mt-1 block w-full rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 text-ink"
              />
            </label>
            {customError && <p className="text-danger">{customError}</p>}
            <button
              type="submit"
              disabled={customBusy || !packName.trim()}
              className="rounded-[var(--radius-control)] bg-brand px-3 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
            >
              {customBusy ? 'Saving…' : 'Save pack'}
            </button>
          </form>
        )}

        <div className="space-y-2">
          {catalog.research_packs.map((pack) => (
            <div
              key={pack.pack_id}
              data-testid={`pack-card-${pack.pack_id}`}
              className="rounded-[var(--radius-card)] border border-border bg-surface p-3"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-semibold text-ink">{pack.name}</span>
                    {!pack.is_builtin && (
                      <span className="rounded-[var(--radius-pill)] bg-brand-soft px-1.5 py-0.5 text-[10px] font-medium text-brand">
                        Custom
                      </span>
                    )}
                  </div>
                  <p className="mt-0.5 text-xs text-ink-muted">{pack.description}</p>
                </div>
                <label className="flex shrink-0 cursor-pointer items-center gap-1.5 text-xs text-ink-muted">
                  <input
                    type="checkbox"
                    aria-label={`Enable ${pack.name}`}
                    checked={pack.enabled}
                    disabled={busyPackId === pack.pack_id}
                    onChange={() => void togglePack(pack)}
                    className="accent-brand"
                  />
                  <span>{pack.enabled ? 'Enabled' : 'Off'}</span>
                </label>
              </div>
              <div className="mt-2 flex flex-wrap gap-1">
                {pack.default_facets.map((facet) => (
                  <span
                    key={facet}
                    className="rounded-[var(--radius-pill)] bg-surface-subtle px-2 py-0.5 text-[10px] text-ink-muted"
                  >
                    {facet}
                  </span>
                ))}
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* 2. Data Connectors */}
      <section className="space-y-2.5" data-testid="extensions-section-connectors">
        <div>
          <h3 className="text-sm font-semibold text-ink">Data Connectors</h3>
          <p className="text-xs text-ink-muted">
            Bring files, feeds, databases, and PDFs into your projects safely.
          </p>
        </div>
        <div className="space-y-2">
          {catalog.connectors.map((conn) => (
            <div
              key={conn.id}
              className="rounded-[var(--radius-card)] border border-border bg-surface p-3"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-ink">{conn.name}</span>
                <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-ink-muted">
                  <span className={`h-2 w-2 rounded-full ${STATUS_DOT[conn.status] ?? 'bg-ink-subtle'}`} />
                  {conn.status_label}
                </span>
              </div>
              <p className="mt-1 text-xs text-ink-muted">{conn.description}</p>
              {conn.config_hint && (
                <p className="mt-1 text-[11px] text-ink-subtle">{conn.config_hint}</p>
              )}
            </div>
          ))}
        </div>
      </section>

      {/* 3. External Tools (MCP Servers) */}
      <section className="space-y-2.5" data-testid="extensions-section-mcp">
        <div>
          <h3 className="text-sm font-semibold text-ink">External Tools (MCP)</h3>
          <p className="text-xs text-ink-muted">
            Connect read-only MCP tool servers and test which tools are safe to expose.
          </p>
        </div>

        {catalog.mcp_servers.length > 0 && (
          <div className="space-y-2">
            {catalog.mcp_servers.map((srv) => (
              <div
                key={srv.name}
                className="rounded-[var(--radius-card)] border border-border bg-surface p-3 text-xs"
              >
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-ink">{srv.name}</span>
                  <span className="text-ink-subtle">{srv.enabled ? 'Enabled' : 'Disabled'}</span>
                </div>
                <p className="mt-0.5 truncate font-mono text-[11px] text-ink-muted">{srv.url}</p>
                {srv.discovered_tools.length > 0 && (
                  <p className="mt-1 text-[11px] text-ink-subtle">
                    Tools: {srv.discovered_tools.join(', ')}
                  </p>
                )}
              </div>
            ))}
          </div>
        )}

        <form
          data-testid="mcp-test-form"
          onSubmit={(e) => void testMcp(e)}
          className="space-y-2 rounded-[var(--radius-card)] border border-border bg-surface-subtle/50 p-3 text-xs"
        >
          <div className="font-medium text-ink">Test an MCP Server</div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <input
              required
              aria-label="MCP server name"
              value={mcpName}
              onChange={(e) => setMcpName(e.target.value)}
              placeholder="Server name (e.g. crm_readonly)"
              className="rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 text-ink"
            />
            <input
              required
              aria-label="MCP server URL"
              value={mcpUrl}
              onChange={(e) => setMcpUrl(e.target.value)}
              placeholder="http://127.0.0.1:8080/mcp"
              className="rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 font-mono text-ink"
            />
          </div>
          <button
            type="submit"
            disabled={mcpBusy || !mcpName.trim() || !mcpUrl.trim()}
            className="rounded-[var(--radius-control)] bg-brand px-3 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
          >
            {mcpBusy ? 'Testing…' : 'Test & Discover Tools'}
          </button>
          {mcpError && <p className="text-danger">{mcpError}</p>}
          {mcpResult && (
            <div
              data-testid="mcp-test-result"
              className={`rounded-[var(--radius-control)] border p-2 ${
                mcpResult.ok ? 'border-ok/40 bg-ok-soft/40' : 'border-danger/40 bg-danger-soft/40'
              }`}
            >
              {mcpResult.ok ? (
                <div className="space-y-1">
                  <div className="font-medium text-ok">
                    Connected to {mcpResult.server} ({mcpResult.tools.length} tool(s) found)
                  </div>
                  {mcpResult.tools.map((tool) => (
                    <div key={tool.name} className="flex items-baseline justify-between gap-2 text-ink">
                      <span className="font-mono text-[11px]">{tool.name}</span>
                      <span className={`text-[10px] ${tool.read_only ? 'text-ok' : 'text-danger'}`}>
                        {tool.read_only ? 'Read-only' : 'Blocked (mutating)'}
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="text-danger">{mcpResult.error || 'Could not reach server'}</div>
              )}
            </div>
          )}
        </form>
      </section>

      {/* 4. Actions & Alerts */}
      <section className="space-y-2.5" data-testid="extensions-section-actions">
        <div>
          <h3 className="text-sm font-semibold text-ink">Actions &amp; Alerts</h3>
          <p className="text-xs text-ink-muted">
            Outgoing workflows and alerts always pause for human approval.
          </p>
        </div>
        <div className="space-y-2">
          {catalog.actions.map((action) => (
            <div
              key={action.id}
              className="rounded-[var(--radius-card)] border border-border bg-surface p-3"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-ink">{action.name}</span>
                <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-ink-muted">
                  <span
                    className={`h-2 w-2 rounded-full ${action.configured ? 'bg-ok' : 'bg-ink-subtle'}`}
                  />
                  {action.configured ? 'Ready' : 'Not configured'}
                </span>
              </div>
              <p className="mt-1 text-xs text-ink-muted">{action.description}</p>
              <p className="mt-1 text-[11px] text-accent">
                Requires human approval before running
              </p>
              {action.config_hint && (
                <p className="mt-0.5 text-[11px] text-ink-subtle">{action.config_hint}</p>
              )}
            </div>
          ))}
        </div>
      </section>
    </div>
  )
}
