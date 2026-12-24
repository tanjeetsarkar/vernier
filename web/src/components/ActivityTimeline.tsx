import { useState } from 'react'

import type { ActivityDetail, SourceCandidate } from '../api/types'
import type { ApprovalItem, StepItem, TimelineItem } from '../lib/timeline'
import { ApprovalCard } from './ApprovalCard'

function StatusDot({ status }: { status: StepItem['status'] }) {
  if (status === 'running') {
    return <span className="inline-block h-2 w-2 shrink-0 animate-pulse rounded-full bg-brand" title="In progress" />
  }
  const color = {
    ok: 'bg-ok',
    error: 'bg-danger',
    skipped: 'bg-border-strong',
    cancelled: 'bg-warn',
  }[status]
  return <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${color}`} title={status} />
}

function Details({ title, rows }: { title: string; rows: ActivityDetail[] }) {
  if (!rows.length) return null
  return (
    <div className="mt-2">
      <div className="text-[10px] font-semibold uppercase tracking-wide text-ink-subtle">{title}</div>
      <dl className="mt-1 grid grid-cols-[minmax(72px,auto)_1fr] gap-x-3 gap-y-1 text-xs">
        {rows.map((row, i) => (
          <div key={i} className="contents">
            <dt className="text-ink-subtle">{row.label}</dt>
            <dd className="whitespace-pre-wrap break-words font-mono text-ink-muted">{row.value}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

function SourcePlan({ intents, candidates }: NonNullable<StepItem['plan']>) {
  return (
    <div className="mt-2 rounded-[var(--radius-control)] border border-border bg-surface-subtle p-2" data-testid="source-plan">
      <div className="mb-1 text-[11px] text-ink-subtle">
        Intent: <span className="font-medium text-ink">{intents.join(', ')}</span>
      </div>
      <ul className="space-y-1">
        {candidates.map((c: SourceCandidate) => (
          <li key={`${c.kind}:${c.source_id}`} className="flex flex-wrap gap-x-1.5 text-[11px]">
            <span className="uppercase tracking-wide text-ink-subtle">{c.kind}</span>
            <span className={c.selected ? 'font-semibold text-ok' : 'text-ink-subtle line-through'}>
              {c.name}
            </span>
            <span className="text-ink-muted">— {c.reason}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function StepRow({ step }: { step: StepItem }) {
  const [open, setOpen] = useState(step.kind === 'routing')
  const expandable =
    step.details.length > 0 || step.callDetails.length > 0 || !!step.plan || step.citations.length > 0
  return (
    <li className="relative pl-4" data-testid="timeline-step" data-kind={step.kind} data-status={step.status}>
      <button
        type="button"
        className="flex w-full items-center gap-2 text-left text-xs disabled:cursor-default"
        onClick={() => setOpen(!open)}
        disabled={!expandable}
      >
        <StatusDot status={step.status} />
        <span className="min-w-0 truncate font-medium text-ink">{step.label}</span>
        {step.tool && (
          <code className="shrink-0 rounded bg-surface-subtle px-1 font-mono text-[10px] text-ink-muted">
            {step.tool}
          </code>
        )}
        <span className="ml-auto shrink-0 font-mono text-[10px] text-ink-subtle">
          {step.status === 'running' ? '…' : `${(step.durationMs / 1000).toFixed(1)}s`}
          {expandable && <span className="ml-1 font-sans">{open ? '▾' : '▸'}</span>}
        </span>
      </button>
      {step.summary && <div className="mt-0.5 pl-4 text-xs text-ink-muted">{step.summary}</div>}
      {open && (
        <div className="pl-4">
          {step.plan && <SourcePlan {...step.plan} />}
          <Details title="Request" rows={step.callDetails} />
          <Details title="Result" rows={step.details} />
          {step.citations.length > 0 && (
            <Details title="Evidence" rows={step.citations.map((id) => ({ label: 'source', value: id }))} />
          )}
        </div>
      )}
    </li>
  )
}

interface Props {
  items: TimelineItem[]
  onDecide: (approval: ApprovalItem, decision: 'approved' | 'rejected', note: string) => Promise<void>
}

export function ActivityTimeline({ items, onDecide }: Props) {
  return (
    <ol className="space-y-2.5 border-l border-border pl-2" data-testid="timeline">
      {items.map((item) => {
        if (item.type === 'step') return <StepRow key={item.id} step={item} />
        if (item.type === 'approval') {
          return (
            <li key={item.id} className="pl-2">
              <ApprovalCard approval={item} onDecide={onDecide} />
            </li>
          )
        }
        return (
          <li
            key={item.id}
            className={`pl-4 text-xs ${
              item.tone === 'thinking' ? 'italic text-ink-subtle' : 'font-medium text-brand'
            }`}
          >
            {item.text}
          </li>
        )
      })}
    </ol>
  )
}
