import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { Decision, DecisionDetail } from '../api/types'
import { CitedMarkdown } from './CitedMarkdown'
import { DecisionCheckIn } from './DecisionCheckIn'
import { ViewCard } from './ViewCanvas'

const CONFIDENCE_STYLE: Record<Decision['confidence'], string> = {
  high: 'bg-ok-soft text-ok',
  medium: 'bg-warn-soft text-warn',
  low: 'bg-danger-soft text-danger',
}

function DecisionBody({
  id,
  projectId,
  onOutcome,
}: {
  id: string
  projectId: string
  onOutcome: (result: Decision) => void
}) {
  const [detail, setDetail] = useState<DecisionDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    api.decision(id, projectId).then(
      (result) => {
        if (live) setDetail(result)
      },
      (e: unknown) => {
        if (live) setError(String(e))
      },
    )
    return () => {
      live = false
    }
  }, [id, projectId])
  if (error) return <p className="text-xs text-danger">{error}</p>
  if (!detail) return <p className="text-xs text-ink-subtle">Loading…</p>
  const d = detail.decision
  return (
    <div className="space-y-3 text-sm">
      <p className="font-medium text-ink">{d.recommendation}</p>
      <CitedMarkdown text={d.rationale} citations={detail.evidence} />
      {d.assumptions.length > 0 && (
        <div>
          <div className="text-xs font-semibold text-ink-subtle">Assumptions</div>
          <ul className="ml-4 list-disc text-xs text-ink-muted">
            {d.assumptions.map((a, i) => (
              <li key={i}>{a}</li>
            ))}
          </ul>
        </div>
      )}
      {d.options.length > 0 && (
        <div className="grid gap-2 sm:grid-cols-2">
          {d.options.map((o, i) => (
            <div key={i} className="rounded-[var(--radius-control)] border border-border bg-surface-subtle/50 p-2.5 text-xs">
              <div className="font-semibold text-ink">{o.label}</div>
              {o.pros.map((p, j) => (
                <div key={`p${j}`} className="text-ok">
                  + {p}
                </div>
              ))}
              {o.cons.map((c, j) => (
                <div key={`c${j}`} className="text-danger">
                  − {c}
                </div>
              ))}
            </div>
          ))}
        </div>
      )}
      <div>
        <div className="text-xs font-semibold text-ink-subtle">Evidence</div>
        <ul className="text-xs text-ink-muted" data-testid="decision-evidence">
          {detail.evidence.map((c) => (
            <li key={c.id} className="truncate">
              {c.source_uri ? (
                <a className="text-brand underline" href={c.source_uri} target="_blank" rel="noreferrer">
                  {c.title}
                </a>
              ) : (
                c.title
              )}
              <span className="ml-1 text-ink-subtle">({c.kind})</span>
            </li>
          ))}
        </ul>
      </div>
      {detail.views.map((v) => (
        <ViewCard key={v.id} view={v} citations={detail.evidence} />
      ))}
      <DecisionCheckIn
        decision={d}
        projectId={projectId}
        onSaved={(decision) => {
          setDetail({ ...detail, decision })
          onOutcome(decision)
        }}
      />
    </div>
  )
}

/** Filterable audit log of recorded decisions with confidence badges and linked evidence. */
export function DecisionsLog({ projectId, refreshKey }: { projectId: string; refreshKey: number }) {
  const [decisions, setDecisions] = useState<Decision[]>([])
  const [filter, setFilter] = useState('')
  const [confidence, setConfidence] = useState<'' | Decision['confidence']>('')
  const [open, setOpen] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    api.decisions(projectId).then(
      (result) => {
        if (!live) return
        setDecisions(result)
        setError(null)
      },
      (e: unknown) => {
        if (live) setError(String(e))
      },
    )
    return () => {
      live = false
    }
  }, [projectId, refreshKey])

  const q = filter.toLowerCase()
  const shown = decisions.filter(
    (d) => (!confidence || d.confidence === confidence) && (!q || `${d.title} ${d.recommendation}`.toLowerCase().includes(q)),
  )

  return (
    <section className="space-y-3" data-testid="decisions-log">
      <div className="flex gap-2">
        <input
          className="h-9 min-w-0 flex-1 rounded-[var(--radius-control)] border border-border bg-surface px-3 text-xs text-ink placeholder:text-ink-subtle focus:border-brand focus:outline-none"
          placeholder="Filter decisions"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        <select
          className="h-9 rounded-[var(--radius-control)] border border-border bg-surface px-2 text-xs text-ink"
          value={confidence}
          onChange={(e) => setConfidence(e.target.value as '' | Decision['confidence'])}
        >
          <option value="">Any confidence</option>
          <option value="high">High</option>
          <option value="medium">Medium</option>
          <option value="low">Low</option>
        </select>
      </div>
      {error && (
        <p role="alert" className="text-xs text-danger">
          {error}
        </p>
      )}
      {!error && !shown.length && (
        <p className="rounded-[var(--radius-card)] border border-dashed border-border-strong bg-surface p-6 text-center text-xs text-ink-muted">
          No decisions recorded yet.
        </p>
      )}
      <ul className="space-y-2">
        {shown.map((d) => (
          <li key={d.id} className="rounded-[var(--radius-card)] border border-border bg-surface p-3">
            <button
              type="button"
              className="flex w-full items-center gap-2 text-left"
              onClick={() => setOpen(open === d.id ? null : d.id)}
            >
              <span className="text-sm font-medium text-ink">{d.title}</span>
              <span className={`ml-auto rounded-full px-2 py-0.5 text-[11px] font-medium ${CONFIDENCE_STYLE[d.confidence]}`}>
                {d.confidence}
              </span>
            </button>
            <div className="mt-0.5 text-[11px] text-ink-subtle">
              {new Date(d.created_at).toLocaleString()} · {d.evidence_ids.length} evidence link(s) · Outcome:{' '}
              <span className="capitalize">{d.outcome_status ?? 'pending'}</span>
              {d.review_at && ` · Review: ${d.review_at.slice(0, 10)}`}
            </div>
            {open === d.id && (
              <div className="mt-3 border-t border-border pt-3">
                <DecisionBody
                  id={d.id}
                  projectId={projectId}
                  onOutcome={(result) => {
                    setDecisions((prev) => prev.map((decision) => (decision.id === result.id ? result : decision)))
                  }}
                />
              </div>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}
