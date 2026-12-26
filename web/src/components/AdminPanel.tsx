import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { AuditEvent, UsageSummary } from '../api/types'

type AdminTab = 'usage' | 'audit' | 'policy'

function fmtTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`
  return String(n)
}

function downloadText(content: string, filename: string, mime: string) {
  const blob = new Blob([content], { type: mime })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

/** Compact Admin-only console rendered inside the existing Sheet drawer. */
export function AdminPanel() {
  const [tab, setTab] = useState<AdminTab>('usage')
  const [usage, setUsage] = useState<UsageSummary | null>(null)
  const [events, setEvents] = useState<AuditEvent[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [exporting, setExporting] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    Promise.all([api.adminUsage(), api.adminAudit({ limit: 100 })]).then(
      ([u, a]) => {
        if (!live) return
        setUsage(u)
        setEvents(a)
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

  const handleExport = async (format: 'jsonl' | 'csv') => {
    setExporting(format)
    setError(null)
    try {
      const content = await api.adminAuditExport(format)
      downloadText(
        content,
        `audit.${format}`,
        format === 'csv' ? 'text/csv' : 'application/x-ndjson',
      )
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setExporting(null)
    }
  }

  return (
    <div className="space-y-4 text-xs" data-testid="admin-panel">
      <div className="flex gap-1 rounded-[var(--radius-control)] bg-surface-subtle p-0.5">
        {(
          [
            ['usage', 'Usage & Budgets'],
            ['audit', 'Audit Log'],
            ['policy', 'Models & Policy'],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            data-testid={`admin-tab-${id}`}
            onClick={() => setTab(id)}
            className={`flex-1 rounded-[calc(var(--radius-control)-2px)] px-2.5 py-1.5 font-medium transition-colors ${
              tab === id ? 'bg-surface text-ink shadow-xs' : 'text-ink-muted hover:text-ink'
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
          {error}
        </p>
      )}

      {loading && <p className="text-ink-muted">Loading governance telemetry…</p>}

      {!loading && tab === 'usage' && usage && (
        <div className="space-y-4" data-testid="admin-usage-view">
          <div className="flex items-center justify-between text-[11px] text-ink-subtle">
            <span>Monthly usage summary</span>
            <span className="font-mono">{usage.month}</span>
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <div className="rounded-[var(--radius-card)] border border-border bg-surface p-2.5">
              <div className="text-[11px] text-ink-subtle">Tokens</div>
              <div className="mt-0.5 text-sm font-semibold text-ink">{fmtTokens(usage.total_tokens)}</div>
            </div>
            <div className="rounded-[var(--radius-card)] border border-border bg-surface p-2.5">
              <div className="text-[11px] text-ink-subtle">Est. USD cost</div>
              <div className="mt-0.5 text-sm font-semibold text-ink">
                ${usage.total_estimated_cost_usd.toFixed(4)}
              </div>
            </div>
            <div className="rounded-[var(--radius-card)] border border-border bg-surface p-2.5">
              <div className="text-[11px] text-ink-subtle">Avg run latency</div>
              <div className="mt-0.5 text-sm font-semibold text-ink">
                {Math.round(usage.avg_run_latency_ms)} ms
              </div>
            </div>
            <div className="rounded-[var(--radius-card)] border border-border bg-surface p-2.5">
              <div className="text-[11px] text-ink-subtle">DLQ rate</div>
              <div className="mt-0.5 text-sm font-semibold text-ink">
                {(usage.dlq_rate * 100).toFixed(1)}%
              </div>
            </div>
          </div>

          <section className="space-y-1.5">
            <h4 className="font-semibold text-ink">By project</h4>
            {usage.by_project.length === 0 ? (
              <p className="text-ink-subtle">No LLM usage recorded this month.</p>
            ) : (
              usage.by_project.map((row) => (
                <div
                  key={row.key}
                  className="flex items-center justify-between gap-2 rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5"
                >
                  <span className="truncate font-mono text-[11px] text-ink">{row.key}</span>
                  <span
                    className={`shrink-0 font-medium ${
                      row.exceeded ? 'text-danger' : row.warn ? 'text-warn' : 'text-ink-muted'
                    }`}
                  >
                    {fmtTokens(row.total_tokens)}
                    {row.monthly_token_budget > 0 ? ` / ${fmtTokens(row.monthly_token_budget)}` : ''}
                  </span>
                </div>
              ))
            )}
          </section>

          {usage.by_user.length > 0 && (
            <section className="space-y-1.5">
              <h4 className="font-semibold text-ink">By user</h4>
              {usage.by_user.map((row) => (
                <div
                  key={row.key}
                  className="flex items-center justify-between rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5"
                >
                  <span className="truncate text-ink">{row.key}</span>
                  <span className="text-ink-muted">
                    {fmtTokens(row.total_tokens)} · ${row.estimated_cost_usd.toFixed(4)}
                  </span>
                </div>
              ))}
            </section>
          )}
        </div>
      )}

      {!loading && tab === 'audit' && (
        <div className="space-y-3" data-testid="admin-audit-view">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-ink-muted">Latest {events.length} append-only event(s)</span>
            <div className="flex gap-1.5">
              <button
                type="button"
                disabled={exporting !== null}
                onClick={() => void handleExport('jsonl')}
                className="rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 font-medium text-ink hover:border-brand disabled:opacity-50"
              >
                {exporting === 'jsonl' ? 'Exporting…' : 'Export JSONL'}
              </button>
              <button
                type="button"
                disabled={exporting !== null}
                onClick={() => void handleExport('csv')}
                className="rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 font-medium text-ink hover:border-brand disabled:opacity-50"
              >
                {exporting === 'csv' ? 'Exporting…' : 'Export CSV'}
              </button>
            </div>
          </div>

          {events.length === 0 ? (
            <p className="text-ink-subtle">No audit events recorded yet.</p>
          ) : (
            <div className="space-y-1.5">
              {events.map((ev) => (
                <div
                  key={ev.event_id}
                  className="rounded-[var(--radius-control)] border border-border bg-surface p-2"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[11px] font-semibold text-ink">{ev.action}</span>
                    <span
                      className={`rounded-full px-1.5 py-0.5 text-[10px] font-medium ${
                        ev.outcome === 'ok'
                          ? 'bg-ok-soft text-ok'
                          : ev.outcome === 'denied'
                            ? 'bg-warn-soft text-warn'
                            : 'bg-danger-soft text-danger'
                      }`}
                    >
                      {ev.outcome}
                    </span>
                  </div>
                  <div className="mt-0.5 text-[11px] text-ink-muted">
                    {ev.actor_id} ({ev.actor_role})
                    {ev.target_id ? ` → ${ev.target_id}` : ''}
                  </div>
                  <div className="mt-0.5 text-[10px] text-ink-subtle">
                    {new Date(ev.timestamp).toLocaleString()}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {!loading && tab === 'policy' && usage && (
        <div className="space-y-3" data-testid="admin-policy-view">
          <div className="space-y-1.5 rounded-[var(--radius-card)] border border-border bg-surface p-3">
            <h4 className="font-semibold text-ink">Dual-Model Routing &amp; Default Budget</h4>
            <div className="grid grid-cols-1 gap-1 font-mono text-[11px] text-ink-muted">
              <div>primary: {usage.models.primary ?? '—'}</div>
              <div>fast: {usage.models.fast ?? '—'}</div>
              <div>embedding: {usage.models.embedding ?? '—'}</div>
              <div>
                default monthly cap:{' '}
                {usage.default_project_monthly_tokens > 0
                  ? `${fmtTokens(usage.default_project_monthly_tokens)} tokens`
                  : 'unlimited'}
              </div>
            </div>
          </div>

          <div className="space-y-1.5 rounded-[var(--radius-card)] border border-border bg-surface-subtle/60 p-3">
            <h4 className="font-semibold text-ink">Operator CLI Commands</h4>
            <pre className="overflow-x-auto font-mono text-[11px] text-ink-muted">
{`omni-bi admin create-user --email user@co.com --role analyst
omni-bi admin set-role --email user@co.com --role approver
omni-bi admin set-budget --project prj_default --tokens 2000000
omni-bi admin export-audit --out audit.jsonl`}
            </pre>
          </div>
        </div>
      )}
    </div>
  )
}
