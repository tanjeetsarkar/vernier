import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { Decision, DecisionDetail } from '../api/types'
import { CitedMarkdown } from './CitedMarkdown'
import { DecisionCheckIn } from './DecisionCheckIn'
import { ViewCard } from './ViewCanvas'

const CONFIDENCE_STYLE: Record<Decision['confidence'], string> = {
  high: 'bg-emerald-100 text-emerald-700',
  medium: 'bg-amber-100 text-amber-700',
  low: 'bg-rose-100 text-rose-700',
}

function DecisionBody({ id, projectId, onOutcome }: { id: string; projectId: string; onOutcome: (result: Decision) => void }) {
  const [detail, setDetail] = useState<DecisionDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    api.decision(id, projectId).then(
      (result) => { if (live) setDetail(result) },
      (e: unknown) => { if (live) setError(String(e)) },
    )
    return () => { live = false }
  }, [id, projectId])
  if (error) return <p className="text-xs text-rose-600">{error}</p>
  if (!detail) return <p className="text-xs text-slate-400">Loading…</p>
  const d = detail.decision
  return (
    <div className="space-y-2 text-sm">
      <p className="font-medium text-slate-800">{d.recommendation}</p>
      <CitedMarkdown text={d.rationale} citations={detail.evidence} />
      {d.assumptions.length > 0 && (
        <div>
          <div className="text-xs font-semibold text-slate-500">Assumptions</div>
          <ul className="ml-4 list-disc text-xs text-slate-600">
            {d.assumptions.map((a, i) => <li key={i}>{a}</li>)}
          </ul>
        </div>
      )}
      {d.options.length > 0 && (
        <div className="grid gap-2 sm:grid-cols-2">
          {d.options.map((o, i) => (
            <div key={i} className="rounded border border-slate-200 p-2 text-xs">
              <div className="font-semibold">{o.label}</div>
              {o.pros.map((p, j) => <div key={`p${j}`} className="text-emerald-700">+ {p}</div>)}
              {o.cons.map((c, j) => <div key={`c${j}`} className="text-rose-700">− {c}</div>)}
            </div>
          ))}
        </div>
      )}
      <div>
        <div className="text-xs font-semibold text-slate-500">Evidence</div>
        <ul className="text-xs" data-testid="decision-evidence">
          {detail.evidence.map((c) => (
            <li key={c.id} className="truncate">
              {c.source_uri ? <a className="text-sky-700 underline" href={c.source_uri} target="_blank" rel="noreferrer">{c.title}</a> : c.title}
              <span className="ml-1 text-slate-400">({c.kind})</span>
            </li>
          ))}
        </ul>
      </div>
      {detail.views.map((v) => <ViewCard key={v.id} view={v} citations={detail.evidence} />)}
      <DecisionCheckIn decision={d} projectId={projectId} onSaved={(decision) => {
        setDetail({ ...detail, decision })
        onOutcome(decision)
      }} />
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
      (e: unknown) => { if (live) setError(String(e)) },
    )
    return () => { live = false }
  }, [projectId, refreshKey])

  const q = filter.toLowerCase()
  const shown = decisions.filter(
    (d) =>
      (!confidence || d.confidence === confidence) &&
      (!q || `${d.title} ${d.recommendation}`.toLowerCase().includes(q)),
  )

  return (
    <section className="space-y-2" data-testid="decisions-log">
      <div className="flex gap-2">
        <input className="min-w-0 flex-1 rounded border border-slate-300 px-2 py-1 text-xs" placeholder="Filter decisions" value={filter} onChange={(e) => setFilter(e.target.value)} />
        <select className="rounded border border-slate-300 px-1 text-xs" value={confidence} onChange={(e) => setConfidence(e.target.value as '' | Decision['confidence'])}>
          <option value="">Any confidence</option>
          <option value="high">High</option>
          <option value="medium">Medium</option>
          <option value="low">Low</option>
        </select>
      </div>
      {error && <p role="alert" className="text-xs text-rose-600">{error}</p>}
      {!error && !shown.length && <p className="text-sm text-slate-400">No decisions recorded yet.</p>}
      <ul className="space-y-2">
        {shown.map((d) => (
          <li key={d.id} className="rounded-lg border border-slate-200 bg-white p-2">
            <button type="button" className="flex w-full items-center gap-2 text-left" onClick={() => setOpen(open === d.id ? null : d.id)}>
              <span className="font-medium text-slate-800">{d.title}</span>
              <span className={`ml-auto rounded-full px-2 py-0.5 text-[11px] ${CONFIDENCE_STYLE[d.confidence]}`}>{d.confidence}</span>
            </button>
            <div className="text-[11px] text-slate-400">
              {new Date(d.created_at).toLocaleString()} · {d.evidence_ids.length} evidence link(s) · Outcome: <span className="capitalize">{d.outcome_status ?? 'pending'}</span>
              {d.review_at && ` · Review: ${d.review_at.slice(0, 10)}`}
            </div>
            {open === d.id && <div className="mt-2">
              <DecisionBody id={d.id} projectId={projectId} onOutcome={(result) => {
                setDecisions((prev) => prev.map((decision) => decision.id === result.id ? result : decision))
              }} />
            </div>}
          </li>
        ))}
      </ul>
    </section>
  )
}
