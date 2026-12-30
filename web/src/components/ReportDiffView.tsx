import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { BlockDiff, ReportVersionDiff, ReportVersionSummary } from '../api/reportTypes'

interface Props {
  projectId: string
  versions: ReportVersionSummary[]
  latestVersion: number
  onSuggestionChanged: () => void
}

const BADGE_CLASSES: Record<BlockDiff['change_type'], string> = {
  added: 'bg-ok-soft text-ok',
  updated: 'bg-brand-soft text-brand',
  removed: 'bg-danger-soft text-danger',
  locked_suggestion: 'bg-accent-soft text-accent',
}

/** "What Changed & Why" version diff view with inline Apply/Dismiss controls for locked slots. */
export function ReportDiffView({ projectId, versions, latestVersion, onSuggestionChanged }: Props) {
  const [fromVer, setFromVer] = useState<number>(Math.max(0, latestVersion - 1))
  const [toVer, setToVer] = useState<number>(latestVersion)
  const [diffState, setDiffState] = useState<{ key: string; diff: ReportVersionDiff | null; error: string | null } | null>(null)
  const [busySlot, setBusySlot] = useState<string | null>(null)
  const [revision, setRevision] = useState(0)

  const fetchKey = `${projectId}:${fromVer}:${toVer}:${revision}`
  const diff = diffState?.key === fetchKey ? diffState.diff : null
  const error = diffState?.key === fetchKey ? diffState.error : null
  const loading = diffState?.key !== fetchKey

  useEffect(() => {
    let live = true
    api.reportDiff(projectId, fromVer, toVer).then(
      (res) => {
        if (live) setDiffState({ key: fetchKey, diff: res, error: null })
      },
      (e: unknown) => {
        if (live) setDiffState({ key: fetchKey, diff: null, error: e instanceof Error ? e.message : String(e) })
      },
    )
    return () => {
      live = false
    }
  }, [projectId, fromVer, toVer, fetchKey])

  const act = async (slotId: string, action: 'apply' | 'dismiss') => {
    if (!diff) return
    setBusySlot(slotId)
    try {
      if (action === 'apply') {
        await api.applyLockedSuggestion(projectId, diff.id, slotId)
      } else {
        await api.dismissLockedSuggestion(projectId, diff.id, slotId)
      }
      setRevision((n) => n + 1)
      onSuggestionChanged()
    } finally {
      setBusySlot(null)
    }
  }

  const verOptions = [0, ...versions.map((v) => v.version)]
  const uniqueVers = Array.from(new Set(verOptions)).sort((a, b) => a - b)

  return (
    <div className="space-y-4 text-xs" data-testid="report-diff-view">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-card)] border border-border bg-surface p-3">
        <div>
          <h3 className="text-sm font-semibold text-ink">What Changed &amp; Why</h3>
          {diff && <p className="mt-0.5 text-ink-muted">{diff.summary}</p>}
        </div>
        <div className="flex items-center gap-2 font-mono text-[11px]">
          <select
            aria-label="From version"
            value={fromVer}
            onChange={(e) => setFromVer(Number(e.target.value))}
            className="rounded border border-border bg-canvas px-1.5 py-1 text-ink"
          >
            {uniqueVers.map((v) => (
              <option key={v} value={v}>
                {v === 0 ? 'Empty (v0)' : `v${v}`}
              </option>
            ))}
          </select>
          <span className="text-ink-subtle">→</span>
          <select
            aria-label="To version"
            value={toVer}
            onChange={(e) => setToVer(Number(e.target.value))}
            className="rounded border border-border bg-canvas px-1.5 py-1 text-ink"
          >
            {uniqueVers
              .filter((v) => v > 0)
              .map((v) => (
                <option key={v} value={v}>
                  v{v}
                </option>
              ))}
          </select>
          {diff && (
            <span className="rounded-full bg-surface-subtle px-2 py-0.5 text-[10px] text-ink-muted">
              {diff.trigger_reason.replaceAll('_', ' ')}
            </span>
          )}
        </div>
      </div>

      {loading && <p className="text-ink-muted">Computing diff…</p>}
      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
          {error}
        </p>
      )}

      {diff && diff.block_diffs.length === 0 && (
        <div className="rounded-[var(--radius-card)] border border-dashed border-border-strong bg-surface p-6 text-center text-ink-muted">
          No section differences between v{fromVer} and v{toVer}.
        </div>
      )}

      {diff &&
        diff.block_diffs.map((bd) => (
          <article
            key={`${bd.slot_id}:${bd.block_id}:${bd.change_type}`}
            data-testid={`diff-card-${bd.slot_id}`}
            className="space-y-2.5 rounded-[var(--radius-card)] border border-border bg-surface p-3.5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <h4 className="text-sm font-semibold text-ink">{bd.title}</h4>
                <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${BADGE_CLASSES[bd.change_type]}`}>
                  {bd.change_type.replaceAll('_', ' ')}
                </span>
                {bd.change_type === 'locked_suggestion' && (
                  <span className="rounded-full bg-surface-subtle px-2 py-0.5 text-[10px] text-ink-muted">
                    {bd.status}
                  </span>
                )}
              </div>
              <span className="font-mono text-[10px] text-ink-subtle">{bd.slot_id}</span>
            </div>

            {bd.why_changed && (
              <p className="text-[11px] text-ink-muted">
                <span className="font-medium text-ink">Why:</span> {bd.why_changed}
              </p>
            )}

            {bd.kpi_deltas.length > 0 && (
              <div className="flex flex-wrap gap-1.5" data-testid="diff-kpi-deltas">
                {bd.kpi_deltas.map((kd) => (
                  <span
                    key={kd.label}
                    className="inline-flex items-center gap-1 rounded-full border border-border bg-surface-subtle px-2 py-0.5 font-mono text-[11px]"
                  >
                    <span className="font-sans text-ink-muted">{kd.label}:</span>
                    <span>{String(kd.before)} → {String(kd.after)}</span>
                    {kd.delta_pct !== null && (
                      <span className={kd.delta_pct >= 0 ? 'text-ok' : 'text-danger'}>
                        ({kd.delta_pct >= 0 ? '+' : ''}
                        {kd.delta_pct}%)
                      </span>
                    )}
                  </span>
                ))}
              </div>
            )}

            {(bd.before_excerpt || bd.after_excerpt) && (
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                {bd.before_excerpt && (
                  <div className="rounded border border-border/70 bg-danger-soft/20 p-2 text-[11px] text-ink-muted">
                    <span className="mb-1 block font-semibold text-danger">Before</span>
                    {bd.before_excerpt}
                  </div>
                )}
                {bd.after_excerpt && (
                  <div className="rounded border border-border/70 bg-ok-soft/25 p-2 text-[11px] text-ink">
                    <span className="mb-1 block font-semibold text-ok">
                      {bd.change_type === 'locked_suggestion' ? 'Suggested Update' : 'After'}
                    </span>
                    {bd.after_excerpt}
                  </div>
                )}
              </div>
            )}

            {bd.new_source_ids.length > 0 && (
              <div className="flex flex-wrap items-center gap-1 text-[10px] text-ink-subtle">
                <span>New sources:</span>
                {bd.new_source_ids.map((sid) => (
                  <span key={sid} className="rounded bg-surface-subtle px-1.5 py-0.5 font-mono">
                    {sid}
                  </span>
                ))}
              </div>
            )}

            {bd.change_type === 'locked_suggestion' && bd.status === 'pending' && (
              <div className="flex items-center gap-2 border-t border-border pt-2">
                <button
                  type="button"
                  data-testid={`diff-apply-${bd.slot_id}`}
                  disabled={busySlot === bd.slot_id}
                  onClick={() => void act(bd.slot_id, 'apply')}
                  className="rounded-[var(--radius-control)] bg-brand px-3 py-1 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
                >
                  Apply suggestion
                </button>
                <button
                  type="button"
                  data-testid={`diff-dismiss-${bd.slot_id}`}
                  disabled={busySlot === bd.slot_id}
                  onClick={() => void act(bd.slot_id, 'dismiss')}
                  className="rounded-[var(--radius-control)] border border-border px-3 py-1 text-ink-muted hover:text-ink disabled:opacity-50"
                >
                  Dismiss
                </button>
              </div>
            )}
          </article>
        ))}
    </div>
  )
}
