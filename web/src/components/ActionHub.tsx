import { useCallback, useEffect, useState } from 'react'

import { api } from '../api/client'
import type { ApprovalRequest, PluginInfo, SemanticEntry, Watch } from '../api/types'
import type { RunSession } from '../lib/useRun'
import { ApprovalCard } from './ApprovalCard'
import { DecisionsLog } from './DecisionsLog'

interface Props {
  projectId: string
  sessions: Record<string, RunSession | undefined>
  decisionRefreshKey: number
  onChanged: () => void
}

/** Unified Actions destination: HITL approvals, decisions/check-ins, watches, and channels. */
export function ActionHub({ projectId, sessions, decisionRefreshKey, onChanged }: Props) {
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([])
  const [plugins, setPlugins] = useState<PluginInfo[]>([])
  const [watches, setWatches] = useState<Watch[]>([])
  const [endorsedQueries, setEndorsedQueries] = useState<SemanticEntry[]>([])
  const [creatingWatch, setCreatingWatch] = useState(false)
  const [watchName, setWatchName] = useState('')
  const [watchEntryId, setWatchEntryId] = useState('')
  const [watchCron, setWatchCron] = useState('0 */6 * * *')
  const [watchMsg, setWatchMsg] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)

  const refresh = useCallback(() => {
    let live = true
    Promise.all([
      api.approvals(projectId, 'pending').catch(() => [] as ApprovalRequest[]),
      api.plugins().catch(() => [] as PluginInfo[]),
      api.watches(projectId).catch(() => [] as Watch[]),
      api.semantic(projectId).catch(() => [] as SemanticEntry[]),
    ]).then(
      ([pending, pluginList, watchList, semanticList]) => {
        if (!live) return
        setApprovals(pending)
        setPlugins(pluginList.filter((p) => p.category === 'action'))
        setWatches(watchList)
        setEndorsedQueries(semanticList.filter((e) => Boolean(e.sql_expression?.trim())))
        setError(null)
      },
      (e: unknown) => {
        if (live) setError(String(e))
      },
    )
    return () => {
      live = false
    }
  }, [projectId])

  useEffect(() => refresh(), [refresh, decisionRefreshKey])

  const decideStored = async (approvalId: string, decision: 'approved' | 'rejected', note: string) => {
    setBusyId(approvalId)
    try {
      await api.decide(approvalId, decision, note, projectId)
      setApprovals((prev) => prev.filter((a) => a.id !== approvalId))
      onChanged()
    } finally {
      setBusyId(null)
    }
  }

  const createWatch = async () => {
    const entryId = watchEntryId || endorsedQueries[0]?.id
    if (!watchName.trim() || !entryId) return
    setWatchMsg(null)
    try {
      await api.createWatch(
        { name: watchName.trim(), semantic_entry_id: entryId, cron_expr: watchCron.trim() },
        projectId,
      )
      setWatchName('')
      setCreatingWatch(false)
      setWatchMsg('Watch created.')
      refresh()
    } catch (e) {
      setWatchMsg(e instanceof Error ? e.message : String(e))
    }
  }

  const livePending = Object.values(sessions).flatMap((session) => {
    if (!session) return []
    return session.state.items
      .filter((i) => i.type === 'approval' && !i.resolution)
      .map((item) => ({ item, session }))
  })
  const liveIds = new Set(livePending.map((entry) => entry.item.id))
  const storedOnly = approvals.filter((a) => !liveIds.has(a.id))
  const totalPending = livePending.length + storedOnly.length

  return (
    <main
      className="mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col gap-6 overflow-y-auto px-4 py-6 max-md:pb-[calc(5.5rem+env(safe-area-inset-bottom))]"
      data-testid="action-hub"
    >
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink">Monitors &amp; Queue</h1>
          <p className="text-xs text-ink-muted">Review Queue approvals, recorded decisions, scheduled monitors, and connected channels.</p>
        </div>
      </header>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-xs text-danger">
          {error}
        </p>
      )}

      {/* Pending HITL Approvals */}
      <section className="space-y-2.5">
        <h2 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">
          Review Queue ({totalPending})
        </h2>
        {totalPending === 0 ? (
          <div className="rounded-[var(--radius-card)] border border-dashed border-border-strong bg-surface p-6 text-center text-xs text-ink-muted">
            No pending approvals right now. Actions always pause here before executing.
          </div>
        ) : (
          <div className="space-y-2.5">
            {livePending.map(({ item, session }) =>
              item.type === 'approval' ? (
                <ApprovalCard
                  key={item.id}
                  approval={item}
                  onDecide={(approval, decision, note) => session.decide(approval.id, decision, note)}
                />
              ) : null,
            )}
            {storedOnly.map((a) => (
              <div key={a.id} className={busyId === a.id ? 'opacity-60' : ''}>
                <ApprovalCard
                  approval={{
                    type: 'approval',
                    id: a.id,
                    action: a.action_plugin,
                    label: a.action_plugin,
                    reason: a.reason,
                    details: Object.entries(a.action_args).map(([label, value]) => ({
                      label,
                      value: typeof value === 'string' ? value : JSON.stringify(value),
                    })),
                  }}
                  onDecide={(approval, decision, note) => decideStored(approval.id, decision, note)}
                />
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Recurring Watches */}
      <section className="space-y-2.5" data-testid="watches-section">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">
            Monitors ({watches.length})
          </h2>
          {endorsedQueries.length > 0 && (
            <button
              type="button"
              onClick={() => setCreatingWatch((v) => !v)}
              className="rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs font-medium text-brand hover:border-brand"
            >
              {creatingWatch ? 'Cancel' : '+ New watch'}
            </button>
          )}
        </div>

        {creatingWatch && (
          <form
            className="grid gap-2 rounded-[var(--radius-card)] border border-border bg-surface p-3 text-xs sm:grid-cols-4"
            onSubmit={(e) => {
              e.preventDefault()
              void createWatch()
            }}
          >
            <input
              placeholder="Watch name"
              value={watchName}
              onChange={(e) => setWatchName(e.target.value)}
              className="rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
            />
            <select
              aria-label="Endorsed query"
              value={watchEntryId || endorsedQueries[0]?.id || ''}
              onChange={(e) => setWatchEntryId(e.target.value)}
              className="rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1.5 text-ink"
            >
              {endorsedQueries.map((q) => (
                <option key={q.id} value={q.id}>
                  {q.name}
                </option>
              ))}
            </select>
            <input
              placeholder="0 */6 * * *"
              aria-label="Cron schedule"
              value={watchCron}
              onChange={(e) => setWatchCron(e.target.value)}
              className="rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 font-mono text-ink"
            />
            <button
              type="submit"
              disabled={!watchName.trim()}
              className="rounded-[var(--radius-control)] bg-brand px-3 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
            >
              Create watch
            </button>
          </form>
        )}
        {watchMsg && <p className="text-xs text-ink-muted">{watchMsg}</p>}

        {watches.length === 0 ? (
          <div className="rounded-[var(--radius-card)] border border-dashed border-border-strong bg-surface p-6 text-center text-xs text-ink-muted">
            No recurring watches yet. Endorse a SQL query in Workspace to monitor it on a schedule or on data refresh.
          </div>
        ) : (
          <ul className="space-y-2">
            {watches.map((w) => (
              <li key={w.watch_id} className="flex flex-wrap items-center gap-3 rounded-[var(--radius-card)] border border-border bg-surface px-3.5 py-2.5 text-xs">
                <div className="min-w-0 flex-1">
                  <p className="font-medium text-ink">{w.name}</p>
                  <p className="font-mono text-[11px] text-ink-subtle">
                    {w.cron_expr} · {w.last_status ?? 'never run'}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void api.runWatch(w.watch_id, projectId).then(() => setWatchMsg(`Queued ${w.name}`))}
                  className="rounded-[var(--radius-control)] border border-border px-2.5 py-1 text-[11px] font-medium text-ink hover:border-brand hover:text-brand"
                >
                  Run now
                </button>
                <button
                  type="button"
                  onClick={() => void api.deleteWatch(w.watch_id, projectId).then(refresh)}
                  className="text-[11px] font-medium text-danger hover:underline"
                >
                  Delete
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Decisions Log & Check-ins */}
      <section className="space-y-2.5">
        <h2 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">Decisions &amp; check-ins</h2>
        <DecisionsLog projectId={projectId} refreshKey={decisionRefreshKey} />
      </section>

      {/* Connected Channels */}
      <section className="space-y-2.5">
        <h2 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">Workflow &amp; notification channels</h2>
        {plugins.length === 0 ? (
          <div className="flex flex-col items-center rounded-[var(--radius-card)] border border-dashed border-border-strong bg-surface p-6 text-center">
            <p className="text-xs text-ink-muted">Configure n8n, Windmill, or Apprise URLs in environment settings.</p>
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2">
            {plugins.map((p) => (
              <div key={p.name} className="rounded-[var(--radius-card)] border border-border bg-surface p-3.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono font-medium text-ink">{p.name}</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                      p.available ? 'bg-ok-soft text-ok' : 'bg-surface-subtle text-ink-subtle'
                    }`}
                  >
                    {p.available ? 'ready' : 'not configured'}
                  </span>
                </div>
                <p className="mt-1 text-ink-muted">{p.description}</p>
                {p.unavailable_reason && (
                  <p className="mt-1 text-[11px] text-ink-subtle">{p.unavailable_reason}</p>
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </main>
  )
}
