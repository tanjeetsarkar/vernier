import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { Decision, DecisionOutcome, OutcomeStatus, Watch } from '../api/types'

const OUTCOME_LABEL: Record<OutcomeStatus, string> = {
  pending: 'Pending',
  confirmed: 'Confirmed',
  partial: 'Partial',
  wrong: 'Wrong',
}

function fields(decision: Decision) {
  return {
    status: decision.outcome_status ?? 'pending',
    date: decision.review_at?.slice(0, 10) ?? '',
    actual: decision.actual_outcome ?? '',
    lessons: decision.lessons_learned ?? '',
  }
}

const INPUT =
  'w-full min-w-0 rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 text-sm text-ink focus:border-brand focus:outline-none disabled:opacity-50'

export function DecisionCheckIn({
  decision,
  projectId,
  onSaved,
}: {
  decision: Decision
  projectId: string
  onSaved: (decision: Decision) => void
}) {
  const [draft, setDraft] = useState(() => fields(decision))
  const [watches, setWatches] = useState<Watch[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)

  useEffect(() => {
    let live = true
    api.watches?.(projectId, decision.id).then(
      (rows) => {
        if (live && Array.isArray(rows)) setWatches(rows)
      },
      () => {
        // non-fatal if watches are unavailable
      },
    )
    return () => {
      live = false
    }
  }, [decision.id, projectId])

  const initial = fields(decision)
  const update = <K extends keyof typeof draft>(key: K, value: (typeof draft)[K]) => {
    setDraft((prev) => ({ ...prev, [key]: value }))
    setSaved(false)
  }
  const save = async () => {
    if (busy) return
    setBusy(true)
    setError(null)
    setSaved(false)
    try {
      const outcome: DecisionOutcome = { outcome_status: draft.status }
      if (draft.date !== initial.date) outcome.review_at = draft.date ? new Date(`${draft.date}T00:00:00Z`).toISOString() : null
      if (draft.actual !== initial.actual) outcome.actual_outcome = draft.actual.trim() || null
      if (draft.lessons !== initial.lessons) outcome.lessons_learned = draft.lessons.trim() || null
      const result = await api.recordDecisionOutcome(decision.id, projectId, outcome)
      onSaved(result)
      setDraft(fields(result))
      setSaved(true)
    } catch (e) {
      setError(`Could not save the check-in: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form
      data-testid="decision-check-in"
      className="space-y-2.5 rounded-[var(--radius-card)] border border-border bg-surface-subtle/60 p-3"
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      <h3 className="text-sm font-semibold text-ink">Decision check-in</h3>
      {watches.length > 0 && (
        <div className="space-y-1.5 rounded-[var(--radius-control)] border border-border bg-surface p-2.5 text-xs" data-testid="watch-snapshots">
          <div className="font-medium text-ink">Linked watch snapshots</div>
          {watches.map((w) => {
            const changed = Boolean(w.last_result?.changed)
            const ranAt = typeof w.last_result?.ran_at === 'string' ? w.last_result.ran_at.slice(0, 16).replace('T', ' ') : 'never'
            return (
              <div key={w.watch_id} className="flex flex-wrap items-center justify-between gap-2 text-ink-muted">
                <span>
                  <strong className="text-ink">{w.name}</strong> · {w.last_status ?? 'pending'} · {ranAt}
                </span>
                {changed && (
                  <span className="rounded-full bg-warn-soft px-2 py-0.5 text-[10px] font-medium text-warn">
                    metric changed
                  </span>
                )}
              </div>
            )
          })}
        </div>
      )}
      <div className="grid min-w-0 gap-2 sm:grid-cols-2">
        <label className="min-w-0 space-y-1 text-xs text-ink-muted">
          Outcome status
          <select className={INPUT} disabled={busy} value={draft.status} onChange={(e) => update('status', e.target.value as OutcomeStatus)}>
            {Object.entries(OUTCOME_LABEL).map(([status, label]) => (
              <option key={status} value={status}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label className="min-w-0 space-y-1 text-xs text-ink-muted">
          Review date
          <input className={INPUT} disabled={busy} type="date" value={draft.date} onChange={(e) => update('date', e.target.value)} />
        </label>
      </div>
      <label className="block space-y-1 text-xs text-ink-muted">
        Actual outcome
        <textarea className={INPUT} disabled={busy} rows={2} maxLength={4000} value={draft.actual} onChange={(e) => update('actual', e.target.value)} />
      </label>
      <label className="block space-y-1 text-xs text-ink-muted">
        Lessons learned
        <textarea className={INPUT} disabled={busy} rows={2} maxLength={2000} value={draft.lessons} onChange={(e) => update('lessons', e.target.value)} />
      </label>
      <p className="text-xs text-ink-subtle">Lessons from a partial or wrong outcome may suggest a project rule for review in System Learning.</p>
      <div className="flex flex-wrap items-center gap-2">
        <button
          className="min-h-9 rounded-[var(--radius-control)] bg-brand px-3 text-xs font-medium text-white hover:bg-brand-hover disabled:opacity-50"
          disabled={busy}
        >
          {busy ? 'Saving…' : 'Save check-in'}
        </button>
        {saved && (
          <p className="text-xs text-ok" role="status">
            Check-in saved.
          </p>
        )}
      </div>
      {error && (
        <p className="text-xs text-danger [overflow-wrap:anywhere]" role="alert">
          {error}
        </p>
      )}
    </form>
  )
}
