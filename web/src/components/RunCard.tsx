import { useState } from 'react'

import { api } from '../api/client'
import { activeStep } from '../lib/timeline'
import type { RunSession } from '../lib/useRun'
import { ActivityTimeline } from './ActivityTimeline'
import { CitedMarkdown } from './CitedMarkdown'
import { FreshnessStrip } from './FreshnessStrip'
import { TrustDrawer } from './TrustDrawer'

const STATUS_STYLE: Record<string, string> = {
  queued: 'bg-slate-100 text-slate-600',
  running: 'bg-sky-100 text-sky-700',
  awaiting_approval: 'bg-amber-100 text-amber-800',
  completed: 'bg-emerald-100 text-emerald-700',
  failed: 'bg-rose-100 text-rose-700',
  cancelled: 'bg-slate-200 text-slate-600',
}

interface CardProps {
  projectId: string
  runId: string
  prompt: string
  selected: boolean
  session: RunSession
  onSelect: () => void
  onEndorsed: () => void
}

/** One question and everything the app did to answer it, live. */
export function RunCard({ projectId, runId, prompt, selected, session, onSelect, onEndorsed }: CardProps) {
  const { state, decide, cancel } = session
  const now = activeStep(state)
  const [showSteps, setShowSteps] = useState(true)
  const [endorsed, setEndorsed] = useState<{ ok: boolean; text: string } | null>(null)
  const [endorsing, setEndorsing] = useState(false)
  const canEndorse =
    state.status === 'completed' &&
    state.items.some((i) => i.type === 'step' && i.tool === 'duckdb_sql' && i.status === 'ok')
  const canDraftPlaybook = state.status === 'completed' && !canEndorse &&
    state.items.filter((i) => i.type === 'step' && i.kind === 'tool' && i.tool && i.status === 'ok').length >= 3

  const endorse = async () => {
    setEndorsing(true)
    try {
      if (canEndorse) {
        const entry = await api.endorseRun(runId, undefined, projectId)
        setEndorsed({ ok: true, text: `Saved as endorsed query “${entry.name}”` })
        onEndorsed()
      } else {
        const playbook = await api.draftPlaybook(runId, projectId)
        setEndorsed({ ok: true, text: `Drafted “${playbook.name}”. Activate it in Learning.` })
      }
    } catch (e) {
      setEndorsed({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally {
      setEndorsing(false)
    }
  }

  const live = state.status === 'running' || state.status === 'queued'
  return (
    <article
      className={`rounded-xl border bg-white p-4 shadow-sm ${selected ? 'border-sky-300 ring-1 ring-sky-200' : 'border-slate-200'}`}
      onClick={onSelect}
      data-testid="run-card"
      data-status={state.status}
    >
      <header className="flex items-start gap-2">
        <p className="min-w-0 flex-1 font-medium text-slate-900 [overflow-wrap:anywhere]">{prompt}</p>
        <span className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[state.status]}`} data-testid="run-status">
          {state.status.replace('_', ' ')}
        </span>
        {(live || state.status === 'awaiting_approval') && (
          <button type="button" className="shrink-0 text-xs text-slate-500 hover:text-rose-600" onClick={() => void cancel()}>
            Cancel
          </button>
        )}
      </header>

      {state.model && (
        <p className="mt-1 text-[11px] text-slate-400">
          Model {state.model} · public web search: {state.webSearch} · {state.items.filter((i) => i.type === 'step').length} steps
        </p>
      )}

      {now && (
        <div className="mt-3 flex items-center gap-2 rounded-md bg-sky-50 px-3 py-2 text-sm text-sky-800" data-testid="now-doing" aria-live="polite">
          <span className="h-3 w-3 animate-spin rounded-full border-2 border-sky-300 border-t-sky-700" />
          <span className="font-medium">Now:</span> {now.label}
          {now.tool && <code className="text-xs text-sky-600">{now.tool}</code>}
        </div>
      )}

      <div className="mt-3">
        <button type="button" className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-400 hover:text-slate-600" onClick={() => setShowSteps(!showSteps)}>
          {showSteps ? '▾' : '▸'} What the app did
        </button>
        {showSteps && (
          <ActivityTimeline items={state.items} onDecide={(approval, decision, note) => decide(approval.id, decision, note)} />
        )}
      </div>

      {state.answer !== null && (
        <div className="mt-4 rounded-lg border border-emerald-200 bg-emerald-50/50 p-3" data-testid="final-answer">
          <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-emerald-700">Answer</div>
          {state.provenance && (
            <div className="mb-1.5">
              <FreshnessStrip provenance={state.provenance} />
            </div>
          )}
          <CitedMarkdown
            text={state.answer}
            citations={state.citations}
            unverified={state.unverifiedIds}
            provenance={state.provenance}
          />
          {state.provenance && (
            <div className="mt-2">
              <TrustDrawer provenance={state.provenance} title="How this answer was calculated" />
            </div>
          )}
          {(canEndorse || canDraftPlaybook) && (
            <div className="mt-2 flex flex-wrap items-center gap-2 border-t border-emerald-100 pt-2">
              <button
                type="button"
                className="rounded border border-emerald-300 bg-white px-2 py-0.5 text-xs text-emerald-800 hover:bg-emerald-100 disabled:opacity-50"
                disabled={endorsing || endorsed?.ok === true}
                onClick={(e) => {
                  e.stopPropagation()
                  void endorse()
                }}
                data-testid={canEndorse ? 'endorse-query' : 'draft-playbook'}
                title={canEndorse ? "Save this run's SQL as a trusted query the assistant will reuse" : "Save this run's successful tool steps as a draft playbook"}
              >
                {canEndorse ? '✓ Endorse Query' : 'Draft Playbook'}
              </button>
              {endorsed && (
                <span className={`text-xs ${endorsed.ok ? 'text-emerald-700' : 'text-rose-600'}`} data-testid="endorse-message">
                  {endorsed.text}
                </span>
              )}
            </div>
          )}
        </div>
      )}
      {state.error && state.status !== 'completed' && (
        <p className="mt-3 rounded bg-rose-50 px-3 py-2 text-sm text-rose-700" data-testid="run-error">{state.error}</p>
      )}
    </article>
  )
}
