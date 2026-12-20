import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { KpiItem, StarterQuestion, StarterState } from '../api/types'
import { KpiStripView } from './views/KpiStripView'

interface Props {
  projectId: string
  /** Changes whenever sources change, so the digest refreshes after each ingest. */
  refreshKey: string
  busy: boolean
  onAsk: (prompt: string) => void
}

const INTENT_LABEL: Record<StarterQuestion['intent_hint'], string> = {
  analytics: 'data',
  research: 'documents',
  hybrid: 'data + documents',
  decision: 'decision',
}

/** Empty-thread home: what the app already noticed in your sources, plus one-click questions. */
export function EmptyThreadHome({ projectId, refreshKey, busy, onAsk }: Props) {
  const [state, setState] = useState<StarterState | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    api.starterState(projectId).then(
      (s) => {
        if (!live) return
        setState(s)
        setError(null)
      },
      (e: unknown) => { if (live) setError(String(e)) },
    )
    return () => {
      live = false
    }
  }, [projectId, refreshKey])

  if (error) return <p role="alert" className="text-sm text-rose-600">{error}</p>
  if (!state) return null
  if (!state.digests.length)
    return (
      <div className="rounded-xl border border-dashed border-slate-300 p-6 text-sm text-slate-500" data-testid="empty-thread-home">
        <p className="font-medium text-slate-700">Add a dataset or a news feed to get started.</p>
        <p className="mt-1">
          As soon as a source arrives, the app summarizes it here and suggests questions you can ask with one click. You
          can also type any business question below.
        </p>
      </div>
    )

  const lead = state.digests[0]
  const kpis = lead.headline_view?.kind === 'kpi_strip' ? (lead.headline_view.spec.items as KpiItem[]) : null
  return (
    <div className="space-y-3" data-testid="empty-thread-home">
      <div className="@container rounded-xl border border-slate-200 bg-white p-4 shadow-sm" data-testid="digest-card">
        <p className="text-[11px] uppercase tracking-wide text-slate-400">Auto-digest · {lead.source_kind}</p>
        <h2 className="font-semibold text-slate-800">{lead.headline}</h2>
        <ul className="mt-1 list-disc space-y-0.5 pl-5 text-sm text-slate-600">
          {lead.bullets.map((b) => (
            <li key={b}>{b}</li>
          ))}
        </ul>
        {kpis && (
          <div className="mt-3">
            <KpiStripView items={kpis} />
          </div>
        )}
        {state.digests.length > 1 && (
          <p className="mt-2 text-xs text-slate-500">
            Also new:{' '}
            {state.digests
              .slice(1)
              .map((d) => d.headline)
              .join(' · ')}
          </p>
        )}
      </div>
      <div>
        <p className="mb-1.5 text-sm font-medium text-slate-700">Start with a question</p>
        <div className="flex flex-wrap gap-2" data-testid="starter-chips">
          {state.starter_questions.map((q) => (
            <button
              key={q.label}
              type="button"
              disabled={busy}
              title={q.prompt}
              data-testid="starter-chip"
              data-intent={q.intent_hint}
              className="rounded-full border border-sky-200 bg-sky-50 px-3 py-1.5 text-left text-sm text-sky-800 hover:bg-sky-100 disabled:opacity-50"
              onClick={() => onAsk(q.prompt)}
            >
              {q.label}
              <span className="ml-1.5 text-[10px] uppercase text-sky-500">{INTENT_LABEL[q.intent_hint]}</span>
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}
