// Pure reducer that folds a run's ordered event stream into what the user sees: a live
// timeline of steps (with reasons, outcomes, and expandable details), the source plan,
// rendered views, decisions, pending approvals, and the final cited answer.

import type {
  ActivityDetail,
  Citation,
  ExecutionProvenance,
  RunEvent,
  RunStatus,
  SourceCandidate,
  StepKind,
  StepStatus,
  ViewSpec,
} from '../api/types'

export interface StepItem {
  type: 'step'
  id: string
  kind: StepKind
  label: string
  status: 'running' | StepStatus
  summary: string
  details: ActivityDetail[]
  durationMs: number
  startedAt: string
  tool?: string
  callDetails: ActivityDetail[]
  citations: string[]
  plan?: { intents: string[]; candidates: SourceCandidate[] }
}

export interface NoteItem {
  type: 'note'
  id: string
  text: string
  tone: 'thinking' | 'info' | 'warning'
}

export interface ApprovalItem {
  type: 'approval'
  id: string
  action: string
  label: string
  reason: string
  details: ActivityDetail[]
  resolution?: 'approved' | 'rejected'
  note?: string
}

export type TimelineItem = StepItem | NoteItem | ApprovalItem

export interface DecisionRef {
  id: string
  title: string
  confidence: string
  evidenceIds: string[]
}

export interface RunView {
  status: RunStatus
  lastSeq: number
  model: string
  webSearch: string
  items: TimelineItem[]
  views: ViewSpec[]
  decisions: DecisionRef[]
  pendingApprovalId: string | null
  answer: string | null
  citations: Citation[]
  unverifiedIds: string[]
  provenance: ExecutionProvenance | null
  error: string | null
}

export const emptyRun = (): RunView => ({
  status: 'queued',
  lastSeq: 0,
  model: '',
  webSearch: '',
  items: [],
  views: [],
  decisions: [],
  pendingApprovalId: null,
  answer: null,
  citations: [],
  unverifiedIds: [],
  provenance: null,
  error: null,
})

const str = (value: unknown): string => (typeof value === 'string' ? value : '')
const list = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : [])

function updateStep(state: RunView, id: string, patch: Partial<StepItem>): TimelineItem[] {
  return state.items.map((item) =>
    item.type === 'step' && item.id === id ? { ...item, ...patch } : item,
  )
}

/** Apply one event; events at or below `lastSeq` are ignored so replays are idempotent. */
export function reduceEvent(state: RunView, event: RunEvent): RunView {
  if (event.seq <= state.lastSeq) return state
  const p = event.payload
  const next: RunView = { ...state, lastSeq: event.seq }
  switch (event.event_type) {
    case 'run_started':
      return { ...next, status: 'running', model: str(p.model), webSearch: str(p.web_search) }
    case 'step_started':
      return {
        ...next,
        items: [
          ...state.items,
          {
            type: 'step',
            id: str(p.step_id),
            kind: p.kind as StepKind,
            label: str(p.label),
            status: 'running',
            summary: '',
            details: [],
            durationMs: 0,
            startedAt: event.created_at,
            callDetails: [],
            citations: [],
          },
        ],
      }
    case 'step_completed':
      return {
        ...next,
        items: updateStep(state, str(p.step_id), {
          status: p.status as StepStatus,
          summary: str(p.summary),
          details: list<ActivityDetail>(p.details),
          durationMs: typeof p.duration_ms === 'number' ? p.duration_ms : 0,
        }),
      }
    case 'sources_planned':
      return {
        ...next,
        items: updateStep(state, str(p.step_id), {
          plan: {
            intents: list<string>(p.intents),
            candidates: list<SourceCandidate>(p.candidates),
          },
        }),
      }
    case 'tool_call':
      return {
        ...next,
        items: updateStep(state, str(p.step_id), {
          tool: str(p.tool),
          callDetails: list<ActivityDetail>(p.details),
        }),
      }
    case 'tool_result':
      return {
        ...next,
        items: updateStep(state, str(p.step_id), { citations: list<string>(p.citations) }),
      }
    case 'thinking':
      return {
        ...next,
        items: [
          ...state.items,
          { type: 'note', id: `n${event.seq}`, text: str(p.text), tone: 'thinking' },
        ],
      }
    case 'view_spec':
      return { ...next, views: [...state.views, p as unknown as ViewSpec] }
    case 'decision_created':
      return {
        ...next,
        decisions: [
          ...state.decisions,
          {
            id: str(p.decision_id),
            title: str(p.title),
            confidence: str(p.confidence),
            evidenceIds: list<string>(p.evidence_ids),
          },
        ],
      }
    case 'approval_required':
      return {
        ...next,
        status: 'awaiting_approval',
        pendingApprovalId: str(p.approval_id),
        items: [
          ...state.items,
          {
            type: 'approval',
            id: str(p.approval_id),
            action: str(p.action),
            label: str(p.label) || str(p.action),
            reason: str(p.reason),
            details: list<ActivityDetail>(p.details),
          },
        ],
      }
    case 'approval_resolved': {
      const id = str(p.approval_id)
      return {
        ...next,
        pendingApprovalId: state.pendingApprovalId === id ? null : state.pendingApprovalId,
        items: state.items.map((item) =>
          item.type === 'approval' && item.id === id
            ? { ...item, resolution: p.decision as 'approved' | 'rejected', note: str(p.note) }
            : item,
        ),
      }
    }
    case 'run_resumed':
      return {
        ...next,
        status: 'running',
        items: [
          ...state.items,
          { type: 'note', id: `n${event.seq}`, text: str(p.message), tone: 'info' },
        ],
      }
    case 'run_completed':
      return {
        ...next,
        status: 'completed',
        answer: str(p.final_answer),
        citations: list<Citation>(p.citations),
        unverifiedIds: list<string>(p.unverified_ids),
        provenance: (p.provenance as ExecutionProvenance | undefined) ?? null,
      }
    case 'run_failed':
      return { ...next, status: 'failed', error: str(p.error) || 'Run failed' }
    case 'run_cancelled':
      return {
        ...next,
        status: 'cancelled',
        pendingApprovalId: null,
        error: str(p.reason) || 'Cancelled',
      }
    default:
      return next
  }
}

export const reduceEvents = (events: RunEvent[], start: RunView = emptyRun()): RunView =>
  events.reduce(reduceEvent, start)

/** The step currently in progress (the "now doing" banner), if any. */
export function activeStep(state: RunView): StepItem | null {
  for (let i = state.items.length - 1; i >= 0; i--) {
    const item = state.items[i]
    if (item.type === 'step' && item.status === 'running') return item
  }
  return null
}
