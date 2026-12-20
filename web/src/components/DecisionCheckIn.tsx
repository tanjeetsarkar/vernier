import { useState } from 'react'

import { api } from '../api/client'
import type { Decision, DecisionOutcome, OutcomeStatus } from '../api/types'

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

const INPUT = 'w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1.5 text-sm text-slate-800 disabled:opacity-50'

export function DecisionCheckIn({ decision, projectId, onSaved }: {
  decision: Decision
  projectId: string
  onSaved: (decision: Decision) => void
}) {
  const [draft, setDraft] = useState(() => fields(decision))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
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
      className="space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-3"
      onSubmit={(e) => { e.preventDefault(); void save() }}
    >
      <h3 className="font-semibold text-slate-800">Decision check-in</h3>
      <div className="grid min-w-0 gap-2 sm:grid-cols-2">
        <label className="min-w-0 space-y-1 text-xs text-slate-600">
          Outcome status
          <select className={INPUT} disabled={busy} value={draft.status} onChange={(e) => update('status', e.target.value as OutcomeStatus)}>
            {Object.entries(OUTCOME_LABEL).map(([status, label]) => <option key={status} value={status}>{label}</option>)}
          </select>
        </label>
        <label className="min-w-0 space-y-1 text-xs text-slate-600">
          Review date
          <input className={INPUT} disabled={busy} type="date" value={draft.date} onChange={(e) => update('date', e.target.value)} />
        </label>
      </div>
      <label className="block space-y-1 text-xs text-slate-600">
        Actual outcome
        <textarea className={INPUT} disabled={busy} rows={2} maxLength={4000} value={draft.actual} onChange={(e) => update('actual', e.target.value)} />
      </label>
      <label className="block space-y-1 text-xs text-slate-600">
        Lessons learned
        <textarea className={INPUT} disabled={busy} rows={2} maxLength={2000} value={draft.lessons} onChange={(e) => update('lessons', e.target.value)} />
      </label>
      <p className="text-xs text-slate-500">Lessons from a partial or wrong outcome may suggest a project rule for your review in Learning.</p>
      <div className="flex flex-wrap items-center gap-2">
        <button className="min-h-9 rounded bg-sky-700 px-3 text-xs font-medium text-white hover:bg-sky-800 disabled:opacity-50" disabled={busy}>
          {busy ? 'Saving…' : 'Save check-in'}
        </button>
        {saved && <p className="text-xs text-emerald-700" role="status">Check-in saved.</p>}
      </div>
      {error && <p className="text-xs text-rose-700 [overflow-wrap:anywhere]" role="alert">{error}</p>}
    </form>
  )
}
