// Pure reducer that folds a run's ordered event stream into what the user sees: a live
// timeline of steps (with reasons, outcomes, and expandable details), the source plan,
// organized web sources, rendered views, decisions, pending approvals, and the final cited answer.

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

export interface OrganizedWebSource {
  doc_id: string
  title: string
  domain: string
}

export interface OrganizedWebSummary {
  coverage: string
  sourceCount: number
  docIds: string[]
  sources: OrganizedWebSource[]
  blockedCount: number
  extractedTable: { dataset_id: string; table_name: string; row_count: number } | null
}

export interface CreatedViewRef {
  viewId: string
  kind: string
  title: string
  synthesized: boolean
}

export interface ResearchPlanFacet {
  facet_id: string
  label: string
  search_query: string
  status: string
}

export interface ResearchPlanSummary {
  packId: string
  subject: string
  facets: ResearchPlanFacet[]
}

export interface OntologyUpdateSummary {
  nodesAdded: number
  edgesAdded: number
  totalNodes: number
}

export interface ReportPatchSummary {
  version: number
  changedBlockIds: string[]
}

export interface RunView {
  status: RunStatus
  lastSeq: number
  model: string
  webSearch: string
  items: TimelineItem[]
  views: ViewSpec[]
  createdViews: CreatedViewRef[]
  organized: OrganizedWebSummary | null
  researchPlan: ResearchPlanSummary | null
  ontologyUpdate: OntologyUpdateSummary | null
  lastReportPatch: ReportPatchSummary | null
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
  createdViews: [],
  organized: null,
  researchPlan: null,
  ontologyUpdate: null,
  lastReportPatch: null,
  decisions: [],
  pendingApprovalId: null,
  answer: null,
  citations: [],
  unverifiedIds: [],
  provenance: null,
  error: null,
})

const str = (value: unknown): string => (typeof value === 'string' ? value : '')
const num = (value: unknown): number => (typeof value === 'number' ? value : 0)
const list = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : [])

function updateStep(state: RunView, id: string, patch: Partial<StepItem>): TimelineItem[] {
  return state.items.map((item) =>
    item.type === 'step' && item.id === id ? { ...item, ...patch } : item,
  )
}

function closeRunningSteps(items: TimelineItem[], terminalStatus: StepStatus): TimelineItem[] {
  let changed = false
  const next = items.map((item) => {
    if (item.type === 'step' && item.status === 'running') {
      changed = true
      return { ...item, status: terminalStatus }
    }
    return item
  })
  return changed ? next : items
}

/** Merge persisted ViewSpecs (e.g. synthesized fallback views) without creating duplicates. */
export function mergeViews(state: RunView, incoming: ViewSpec[]): RunView {
  if (!incoming.length) return state
  const seen = new Set(state.views.map((v) => v.id))
  const additions = incoming.filter((v) => v.id && !seen.has(v.id))
  if (!additions.length) return state
  return { ...state, views: [...state.views, ...additions] }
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
          durationMs: num(p.duration_ms),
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
    case 'data_organized': {
      const sourceCount = num(p.source_count)
      const ext = p.extracted_table as { dataset_id?: string; table_name?: string; row_count?: number } | null | undefined
      const organized: OrganizedWebSummary = {
        coverage: str(p.coverage),
        sourceCount,
        docIds: list<string>(p.doc_ids),
        sources: list<OrganizedWebSource>(p.sources),
        blockedCount: num(p.blocked_count),
        extractedTable:
          ext && typeof ext.table_name === 'string'
            ? {
                dataset_id: str(ext.dataset_id),
                table_name: ext.table_name,
                row_count: num(ext.row_count),
              }
            : null,
      }
      const noteText = organized.extractedTable
        ? `Organized ${sourceCount} source(s) into ${organized.extractedTable.table_name} (${organized.extractedTable.row_count} rows)`
        : `Organized ${sourceCount} web source(s)`
      return {
        ...next,
        organized,
        items: [
          ...state.items,
          { type: 'note', id: `org-${event.seq}`, text: noteText, tone: 'info' },
        ],
      }
    }
    case 'research_plan_ready':
      return {
        ...next,
        researchPlan: {
          packId: str(p.pack_id),
          subject: str(p.subject),
          facets: list<ResearchPlanFacet>(p.facets),
        },
      }
    case 'facet_completed': {
      const facetId = str(p.facet_id)
      const status = str(p.status) || 'completed'
      if (!state.researchPlan || !facetId) return next
      return {
        ...next,
        researchPlan: {
          ...state.researchPlan,
          facets: state.researchPlan.facets.map((f) =>
            f.facet_id === facetId ? { ...f, status } : f,
          ),
        },
      }
    }
    case 'ontology_updated':
      return {
        ...next,
        ontologyUpdate: {
          nodesAdded: num(p.nodes_added),
          edgesAdded: num(p.edges_added),
          totalNodes: num(p.total_nodes),
        },
      }
    case 'report_patched':
      return {
        ...next,
        lastReportPatch: {
          version: num(p.version),
          changedBlockIds: list<string>(p.changed_block_ids),
        },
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
    case 'view_spec': {
      const view = p as unknown as ViewSpec
      return mergeViews(next, [view])
    }
    case 'view_created': {
      const viewId = str(p.view_id)
      if (!viewId || state.createdViews.some((v) => v.viewId === viewId)) return next
      return {
        ...next,
        createdViews: [
          ...state.createdViews,
          {
            viewId,
            kind: str(p.kind),
            title: str(p.title),
            synthesized: Boolean(p.synthesized),
          },
        ],
      }
    }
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
        items: closeRunningSteps(state.items, 'ok'),
        answer: str(p.final_answer),
        citations: list<Citation>(p.citations),
        unverifiedIds: list<string>(p.unverified_ids),
        provenance: (p.provenance as ExecutionProvenance | undefined) ?? null,
      }
    case 'run_failed':
      return {
        ...next,
        status: 'failed',
        items: closeRunningSteps(state.items, 'error'),
        error: str(p.error) || 'Run failed',
      }
    case 'run_cancelled':
      return {
        ...next,
        status: 'cancelled',
        items: closeRunningSteps(state.items, 'cancelled'),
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

/** Calm single-line progress label for AnalysisRail. */
export function liveStatusLabel(state: RunView): string | null {
  if (state.status === 'awaiting_approval') return 'Awaiting approval'
  if (state.status === 'failed') return 'Run failed'
  if (state.status === 'cancelled') return 'Cancelled'
  if (state.status === 'completed') {
    const count = Math.max(state.views.length, state.createdViews.length)
    return count > 0 ? `${count} visual${count === 1 ? '' : 's'} ready` : 'Complete'
  }
  const now = activeStep(state)
  if (now) {
    if (now.tool === 'web_search') return 'Searching web…'
    if (now.tool === 'web_fetch') return 'Fetching web sources…'
    if (now.tool === 'duckdb_sql') return 'Querying datasets…'
    if (now.tool === 'create_view') return 'Rendering chart…'
    return now.label
  }
  if (state.organized) return `Structured ${state.organized.sourceCount} source(s)`
  if (state.status === 'queued' || state.status === 'running') return 'Starting analysis…'
  return null
}
