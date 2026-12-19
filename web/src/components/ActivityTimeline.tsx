import { useState } from 'react'

import type { ActivityDetail, SourceCandidate } from '../api/types'
import type { ApprovalItem, StepItem, TimelineItem } from '../lib/timeline'
import { ApprovalCard } from './ApprovalCard'

const KIND_ICON: Record<StepItem['kind'], string> = {
  routing: '🧭',
  probe: '🔎',
  llm: '🧠',
  tool: '🛠️',
  action: '✋',
  synthesis: '✍️',
}

const SOURCE_ICON: Record<SourceCandidate['kind'], string> = {
  dataset: '🗂️',
  documents: '📚',
  document: '📄',
  web: '🌐',
  mcp: '🔌',
}

function StatusDot({ status }: { status: StepItem['status'] }) {
  if (status === 'running')
    return (
      <span className="relative flex h-2.5 w-2.5" title="In progress">
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-sky-400 opacity-75" />
        <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-sky-500" />
      </span>
    )
  const color = {
    ok: 'bg-emerald-500',
    error: 'bg-rose-500',
    skipped: 'bg-slate-300',
    cancelled: 'bg-amber-500',
  }[status]
  return <span className={`inline-block h-2.5 w-2.5 rounded-full ${color}`} title={status} />
}

function Details({ title, rows }: { title: string; rows: ActivityDetail[] }) {
  if (!rows.length) return null
  return (
    <div className="mt-2">
      <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{title}</div>
      <dl className="mt-1 grid grid-cols-[minmax(80px,auto)_1fr] gap-x-3 gap-y-1 text-xs">
        {rows.map((row, i) => (
          <div key={i} className="contents">
            <dt className="text-slate-500">{row.label}</dt>
            <dd className="whitespace-pre-wrap break-words font-mono text-slate-700">{row.value}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

function SourcePlan({ intents, candidates }: NonNullable<StepItem['plan']>) {
  return (
    <div className="mt-2 rounded-md border border-slate-200 bg-slate-50 p-2" data-testid="source-plan">
      <div className="mb-1 text-xs text-slate-500">
        Question type: <span className="font-medium text-slate-700">{intents.join(', ')}</span>
      </div>
      <ul className="space-y-1">
        {candidates.map((c) => (
          <li key={`${c.kind}:${c.source_id}`} className="flex gap-2 text-xs">
            <span>{SOURCE_ICON[c.kind]}</span>
            <span className={c.selected ? 'font-semibold text-emerald-700' : 'text-slate-400 line-through'}>
              {c.name}
            </span>
            <span className="text-slate-500">— {c.reason}</span>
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
    <li className="relative pl-7" data-testid="timeline-step" data-kind={step.kind} data-status={step.status}>
      <span className="absolute left-0 top-0.5 text-base leading-none">{KIND_ICON[step.kind]}</span>
      <button
        type="button"
        className="flex w-full items-center gap-2 text-left disabled:cursor-default"
        onClick={() => setOpen(!open)}
        disabled={!expandable}
      >
        <StatusDot status={step.status} />
        <span className="font-medium text-slate-800">{step.label}</span>
        {step.tool && <code className="rounded bg-slate-100 px-1 text-[11px] text-slate-500">{step.tool}</code>}
        <span className="ml-auto shrink-0 text-[11px] text-slate-400">
          {step.status === 'running' ? 'working…' : `${(step.durationMs / 1000).toFixed(1)}s`}
          {expandable && <span className="ml-1">{open ? '▾' : '▸'}</span>}
        </span>
      </button>
      {step.summary && <div className="mt-0.5 text-sm text-slate-600">{step.summary}</div>}
      {open && (
        <div>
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
    <ol className="space-y-3 border-l border-slate-200 pl-3" data-testid="timeline">
      {items.map((item) => {
        if (item.type === 'step') return <StepRow key={item.id} step={item} />
        if (item.type === 'approval')
          return (
            <li key={item.id}>
              <ApprovalCard approval={item} onDecide={onDecide} />
            </li>
          )
        return (
          <li
            key={item.id}
            className={`pl-7 text-sm italic ${item.tone === 'thinking' ? 'text-slate-500' : 'text-sky-700'}`}
          >
            {item.tone === 'thinking' ? '💭 ' : 'ℹ️ '}
            {item.text}
          </li>
        )
      })}
    </ol>
  )
}
