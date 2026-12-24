import { useState } from 'react'

import { api } from '../api/client'
import { activeStep } from '../lib/timeline'
import type { RunSession } from '../lib/useRun'
import { ActivityTimeline } from './ActivityTimeline'
import { CitedMarkdown } from './CitedMarkdown'
import { FreshnessStrip } from './FreshnessStrip'
import { TrustDrawer } from './TrustDrawer'

const STATUS_STYLE: Record<string, string> = {
  queued: 'bg-surface-subtle text-ink-muted',
  running: 'bg-brand-soft text-brand',
  awaiting_approval: 'bg-accent-soft text-accent',
  completed: 'bg-ok-soft text-ok',
  failed: 'bg-danger-soft text-danger',
  cancelled: 'bg-surface-subtle text-ink-subtle',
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

/** One question and its live synthesis, citations, inline approval, and collapsible steps. */
export function RunCard({ projectId, runId, prompt, selected, session, onSelect, onEndorsed }: CardProps) {
  const { state, decide, cancel } = session
  const now = activeStep(state)
  const [showSteps, setShowSteps] = useState(true)
  const [endorsed, setEndorsed] = useState<{ ok: boolean; text: string } | null>(null)
  const [endorsing, setEndorsing] = useState(false)
  const canEndorse =
    state.status === 'completed' &&
    state.items.some((i) => i.type === 'step' && i.tool === 'duckdb_sql' && i.status === 'ok')
  const canDraftPlaybook =
    state.status === 'completed' &&
    !canEndorse &&
    state.items.filter((i) => i.type === 'step' && i.kind === 'tool' && i.tool && i.status === 'ok').length >= 3

  const endorse = async () => {
    setEndorsing(true)
    try {
      if (canEndorse) {
        const entry = await api.endorseRun(runId, undefined, projectId)
        setEndorsed({ ok: true, text: `Saved as trusted metric “${entry.name}”` })
        onEndorsed()
      } else {
        const playbook = await api.draftPlaybook(runId, projectId)
        setEndorsed({ ok: true, text: `Drafted “${playbook.name}”. Activate it in System Learning.` })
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
      className={`rounded-[var(--radius-card)] border bg-surface p-3.5 transition-colors ${
        selected ? 'border-brand ring-1 ring-brand-soft' : 'border-border'
      }`}
      onClick={onSelect}
      data-testid="run-card"
      data-status={state.status}
    >
      <header className="flex items-start gap-2">
        <p className="min-w-0 flex-1 text-sm font-medium text-ink [overflow-wrap:anywhere]">{prompt}</p>
        <span
          className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${STATUS_STYLE[state.status]}`}
          data-testid="run-status"
        >
          {state.status.replace('_', ' ')}
        </span>
        {(live || state.status === 'awaiting_approval') && (
          <button
            type="button"
            className="shrink-0 text-xs text-ink-subtle hover:text-danger"
            onClick={() => void cancel()}
          >
            Cancel
          </button>
        )}
      </header>

      {state.model && (
        <p className="mt-1 text-[11px] text-ink-subtle">
          <span className="font-mono">{state.model}</span> · web: {state.webSearch} ·{' '}
          {state.items.filter((i) => i.type === 'step').length} steps
        </p>
      )}

      {now && (
        <div
          className="mt-2.5 flex items-center gap-2 rounded-[var(--radius-control)] bg-brand-soft/60 px-2.5 py-1.5 text-xs text-brand"
          data-testid="now-doing"
          aria-live="polite"
        >
          <span className="h-2.5 w-2.5 shrink-0 animate-spin rounded-full border-2 border-brand/30 border-t-brand" />
          <span className="truncate font-medium">{now.label}</span>
          {now.tool && <code className="ml-auto shrink-0 font-mono text-[11px] opacity-80">{now.tool}</code>}
        </div>
      )}

      <div className="mt-3">
        <button
          type="button"
          className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-ink-subtle hover:text-ink"
          onClick={() => setShowSteps(!showSteps)}
        >
          {showSteps ? '▾' : '▸'} Analysis steps
        </button>
        {showSteps && (
          <ActivityTimeline
            items={state.items}
            onDecide={(approval, decision, note) => decide(approval.id, decision, note)}
          />
        )}
      </div>

      {state.answer !== null && (
        <div
          className="mt-3 rounded-[var(--radius-control)] border border-border bg-surface-subtle/60 p-3"
          data-testid="final-answer"
        >
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-brand">Summary</div>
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
              <TrustDrawer provenance={state.provenance} title="Verify sources & SQL" />
            </div>
          )}
          {(canEndorse || canDraftPlaybook) && (
            <div className="mt-2.5 flex flex-wrap items-center gap-2 border-t border-border pt-2">
              <button
                type="button"
                className="rounded-[var(--radius-control)] border border-border-strong bg-surface px-2 py-0.5 text-[11px] font-medium text-ink hover:border-brand hover:text-brand disabled:opacity-50"
                disabled={endorsing || endorsed?.ok === true}
                onClick={(e) => {
                  e.stopPropagation()
                  void endorse()
                }}
                data-testid={canEndorse ? 'endorse-query' : 'draft-playbook'}
                title={
                  canEndorse
                    ? 'Save this run SQL as a trusted metric/query'
                    : 'Save these tool steps as a draft playbook'
                }
              >
                {canEndorse ? 'Save as trusted metric' : 'Draft Playbook'}
              </button>
              {endorsed && (
                <span
                  className={`text-[11px] ${endorsed.ok ? 'text-ok' : 'text-danger'}`}
                  data-testid="endorse-message"
                >
                  {endorsed.text}
                </span>
              )}
            </div>
          )}
        </div>
      )}
      {state.error && state.status !== 'completed' && (
        <p className="mt-2.5 rounded-[var(--radius-control)] bg-danger-soft px-2.5 py-2 text-xs text-danger" data-testid="run-error">
          {state.error}
        </p>
      )}
    </article>
  )
}
