// Thin HTTP + SSE client for the omni-bi API. No business logic lives here.

import type {
  BoardEntity, CanvasPosition, CanvasView, EntityInput, EntityLink, EvidenceCandidate, EvidenceDocument,
  LinkInput, ManualClipResponse, ResolutionJudgement, Statement, TransformJob,
} from './investigationTypes'
import type { AdaptationRecord, AdaptationStatus, Playbook, SourceTelemetry } from './learningTypes'
import type {
  ApprovalRequest,
  Dataset,
  Decision,
  DecisionDetail,
  DecisionOutcome,
  DocumentSummary,
  IngestResponse,
  PluginInfo,
  ProjectPatch,
  ProjectStatus,
  ProjectSummary,
  Run,
  RunEvent,
  SemanticEntry,
  SemanticEntryInput,
  SourceDigest,
  StarterState,
  Thread,
  ViewSpec,
  WorkspaceStatus,
} from './types'

const KEY_STORAGE = 'omni-bi.api-key'

export const apiKey = {
  get: (): string => localStorage.getItem(KEY_STORAGE) ?? '',
  set: (value: string): void => localStorage.setItem(KEY_STORAGE, value),
}

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

function headers(extra: Record<string, string> = {}): Record<string, string> {
  const key = apiKey.get()
  return key ? { 'X-API-Key': key, ...extra } : extra
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method, headers: headers() }
  if (body instanceof FormData) {
    init.body = body
  } else if (body !== undefined) {
    init.body = JSON.stringify(body)
    init.headers = headers({ 'Content-Type': 'application/json' })
  }
  const response = await fetch(path, init)
  if (!response.ok) {
    let detail = response.statusText
    try {
      const data = (await response.json()) as { detail?: unknown }
      detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
    } catch {
      // keep the status text
    }
    throw new ApiError(response.status, detail)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

function scoped(path: string, projectId?: string): string {
  if (!projectId) return path
  return `${path}${path.includes('?') ? '&' : '?'}project_id=${encodeURIComponent(projectId)}`
}

function projectPath(projectId: string): string {
  return `/v1/projects/${encodeURIComponent(projectId)}`
}

export const api = {
  workspace: () => request<WorkspaceStatus>('GET', '/v1/workspace'),
  setWebSearch: (enabled: boolean) =>
    request<WorkspaceStatus>('PUT', '/v1/workspace/settings', { web_search_enabled: enabled }),
  projects: (status: ProjectStatus = 'active') =>
    request<ProjectSummary[]>('GET', `/v1/projects?status=${status}`),
  project: (id: string) => request<ProjectSummary>('GET', projectPath(id)),
  createProject: (name?: string) =>
    request<ProjectSummary>('POST', '/v1/projects', name === undefined ? {} : { name }),
  patchProject: (id: string, patch: ProjectPatch) =>
    request<ProjectSummary>('PATCH', `/v1/projects/${id}`, patch),
  adaptations: (projectId: string, status?: AdaptationStatus) =>
    request<AdaptationRecord[]>('GET', `${projectPath(projectId)}/adaptations${status ? `?status=${status}` : ''}`),
  approveAdaptation: (id: string, projectId: string, promoteGlobal: boolean) =>
    request<AdaptationRecord>('POST', scoped(`/v1/adaptations/${encodeURIComponent(id)}/approve`, projectId), { promote_global: promoteGlobal }),
  dismissAdaptation: (id: string, projectId: string) =>
    request<AdaptationRecord>('POST', scoped(`/v1/adaptations/${encodeURIComponent(id)}/dismiss`, projectId)),
  rollbackAdaptation: (id: string, projectId: string) =>
    request<AdaptationRecord>('POST', scoped(`/v1/adaptations/${encodeURIComponent(id)}/rollback`, projectId)),
  learningSources: (projectId: string) =>
    request<SourceTelemetry[]>('GET', `${projectPath(projectId)}/learning/sources`),
  playbooks: (projectId: string) => request<Playbook[]>('GET', `${projectPath(projectId)}/playbooks`),
  activatePlaybook: (id: string, projectId: string) =>
    request<Playbook>('POST', scoped(`/v1/playbooks/${encodeURIComponent(id)}/activate`, projectId)),
  runPlaybook: (id: string, threadId: string, projectId: string) =>
    request<Run>('POST', scoped(`/v1/playbooks/${encodeURIComponent(id)}/run`, projectId), { thread_id: threadId }),
  board: (id: string) => request<CanvasView>('GET', `${projectPath(id)}/canvas`),
  updateBoard: (id: string, nodes: CanvasPosition[]) =>
    request<CanvasView>('PATCH', `${projectPath(id)}/canvas`, { nodes }),
  addEntity: (id: string, entity: EntityInput) =>
    request<BoardEntity>('POST', `${projectPath(id)}/entities`, entity),
  addBoardLink: (id: string, link: LinkInput) =>
    request<EntityLink>('POST', `${projectPath(id)}/links`, link),
  statements: (id: string, entity: string) =>
    request<Statement[]>('GET', `${projectPath(id)}/entities/${encodeURIComponent(entity)}/statements`),
  resolutionCandidates: (id: string, entity: string) =>
    request<EvidenceCandidate[]>('GET', `${projectPath(id)}/entities/${encodeURIComponent(entity)}/resolution-candidates`),
  recommendedTransforms: (id: string, entity: string) =>
    request<PluginInfo[]>('GET', `${projectPath(id)}/entities/${encodeURIComponent(entity)}/transforms`),
  entityJudgement: (id: string, vote: Omit<ResolutionJudgement, 'automatic'>) =>
    request<ResolutionJudgement>('POST', scoped('/v1/entities/judgements', id), vote),
  undoJudgement: (id: string, a: string, b: string) =>
    request<void>('DELETE', scoped(`/v1/entities/judgements/${encodeURIComponent(a)}/${encodeURIComponent(b)}`, id)),
  nodeClip: (id: string, entity: string, content: File | string) => {
    const form = new FormData()
    if (typeof content === 'string') form.append('html', content)
    else form.append('file', content)
    return request<ManualClipResponse>('POST', `${projectPath(id)}/nodes/${encodeURIComponent(entity)}/manual-clip`, form)
  },
  nodeThumbnail: async (id: string, entity: string, signal: AbortSignal): Promise<Blob> => {
    const response = await fetch(`${projectPath(id)}/nodes/${encodeURIComponent(entity)}/thumbnail`, { headers: headers(), signal })
    if (!response.ok) throw new ApiError(response.status, 'No image preview')
    return await response.blob()
  },
  startTransform: (id: string, entity: string, plugin: string, params: Record<string, unknown>) =>
    request<TransformJob>('POST', `${projectPath(id)}/transforms/run`, { entity_id: entity, plugin_name: plugin, params }),
  transform: (id: string, job: string) =>
    request<TransformJob>('GET', `${projectPath(id)}/transforms/${encodeURIComponent(job)}`),
  document: (id: string, project?: string) =>
    request<EvidenceDocument>('GET', scoped(`/v1/documents/${encodeURIComponent(id)}`, project)),
  datasets: (projectId?: string) => request<Dataset[]>('GET', scoped('/v1/datasets', projectId)),
  documents: (projectId?: string) => request<DocumentSummary[]>('GET', scoped('/v1/documents', projectId)),
  plugins: () => request<PluginInfo[]>('GET', '/v1/plugins'),
  ingest: (plugin: string, params: Record<string, unknown>, projectId?: string) =>
    request<IngestResponse>('POST', '/v1/ingest', { plugin, params, project_id: projectId }),
  upload: (file: File, plugin: string, projectId?: string) => {
    const form = new FormData()
    form.append('file', file)
    form.append('plugin', plugin)
    if (projectId) form.append('project_id', projectId)
    return request<IngestResponse>('POST', '/v1/ingest/upload', form)
  },
  createThread: (title: string, projectId?: string) =>
    request<Thread>('POST', '/v1/threads', { title, project_id: projectId }),
  startRun: (threadId: string, prompt: string, projectId?: string) =>
    request<Run>('POST', scoped(`/v1/threads/${threadId}/runs`, projectId), { prompt }),
  run: (runId: string, projectId?: string) => request<Run>('GET', scoped(`/v1/runs/${runId}`, projectId)),
  cancel: (runId: string, projectId?: string) =>
    request<Run>('POST', scoped(`/v1/runs/${runId}/cancel`, projectId)),
  runViews: (runId: string, projectId?: string) =>
    request<ViewSpec[]>('GET', scoped(`/v1/runs/${runId}/views`, projectId)),
  runEvents: (runId: string, after = 0, projectId?: string) =>
    request<RunEvent[]>('GET', scoped(`/v1/runs/${runId}/events?after=${after}`, projectId)),
  decide: (approvalId: string, decision: 'approved' | 'rejected', note = '', projectId?: string) =>
    request<ApprovalRequest>('POST', scoped(`/v1/approvals/${approvalId}/decide`, projectId), { decision, note }),
  decisions: (projectId?: string) => request<Decision[]>('GET', scoped('/v1/decisions', projectId)),
  decision: (id: string, projectId?: string) => request<DecisionDetail>('GET', scoped(`/v1/decisions/${id}`, projectId)),
  recordDecisionOutcome: (id: string, projectId: string, outcome: DecisionOutcome) =>
    request<Decision>('POST', scoped(`/v1/decisions/${encodeURIComponent(id)}/outcome`, projectId), outcome),
  semantic: (projectId?: string) => request<SemanticEntry[]>('GET', scoped('/v1/semantic', projectId)),
  createSemantic: (entry: SemanticEntryInput, projectId?: string) =>
    request<SemanticEntry>('POST', scoped('/v1/semantic', projectId), entry),
  updateSemantic: (id: string, patch: Partial<SemanticEntryInput>, projectId?: string) =>
    request<SemanticEntry>('PATCH', scoped(`/v1/semantic/${id}`, projectId), patch),
  deleteSemantic: (id: string, projectId?: string) => request<void>('DELETE', scoped(`/v1/semantic/${id}`, projectId)),
  starterState: (projectId?: string) => request<StarterState>('GET', scoped('/v1/workspace/starter-state', projectId)),
  digest: (sourceId: string, projectId?: string) =>
    request<SourceDigest>('GET', scoped(`/v1/sources/${sourceId}/digest`, projectId)),
  endorseRun: (runId: string, name?: string, projectId?: string) =>
    request<SemanticEntry>('POST', scoped(`/v1/runs/${runId}/endorse`, projectId), name ? { name } : {}),
  draftPlaybook: (runId: string, projectId: string) =>
    request<Playbook>('POST', scoped(`/v1/runs/${encodeURIComponent(runId)}/endorse`, projectId), { playbook_only: true }),
}

/** Split an SSE byte stream into complete `data:` payloads; returns the unconsumed remainder. */
export function parseSseChunk<T = RunEvent>(buffer: string): { events: T[]; rest: string } {
  const frames = buffer.split('\n\n')
  const rest = frames.pop() ?? ''
  const events: T[] = []
  for (const frame of frames) {
    const data = frame
      .split('\n')
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n')
    if (data) events.push(JSON.parse(data) as T)
  }
  return { events, rest }
}

export async function followTransform(
  project: string, task: string, signal: AbortSignal, onUpdate: (job: TransformJob) => void,
): Promise<TransformJob> {
  const response = await fetch(`${projectPath(project)}/transforms/${encodeURIComponent(task)}/stream`, {
    headers: headers({ Accept: 'text/event-stream' }),
    signal,
  })
  if (!response.ok || !response.body) throw new ApiError(response.status, 'Could not listen for transform progress')
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      const parsed = parseSseChunk<TransformJob>(buffer + value)
      buffer = parsed.rest
      for (const job of parsed.events) {
        onUpdate(job)
        if (job.status === 'completed' || job.status === 'failed') return job
      }
    }
  } finally {
    await reader.cancel()
  }
  const job = await api.transform(project, task)
  if (job.status === 'queued' || job.status === 'running') throw new Error('Progress disconnected; the transform is still running')
  onUpdate(job)
  return job
}

const CLOSING = new Set(['run_completed', 'run_failed', 'run_cancelled', 'approval_required'])

/**
 * Follow a run's live event stream from `afterSeq`, reconnecting (with replay) on network drops.
 * Resolves when the server closes the stream at a terminal event or an approval pause.
 */
export async function followRun(
  runId: string,
  afterSeq: number,
  onEvent: (event: RunEvent) => void,
  signal: AbortSignal,
  projectId?: string,
): Promise<void> {
  let last = afterSeq
  for (let attempt = 0; !signal.aborted; attempt++) {
    let closed = false
    try {
      const response = await fetch(scoped(`/v1/runs/${runId}/stream?after=${last}`, projectId), {
        headers: headers({ Accept: 'text/event-stream' }),
        signal,
      })
      if (!response.ok || !response.body) throw new ApiError(response.status, 'stream failed')
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
      let buffer = ''
      for (;;) {
        const { value, done } = await reader.read()
        if (done) break
        const parsed = parseSseChunk(buffer + value)
        buffer = parsed.rest
        for (const event of parsed.events) {
          if (signal.aborted) return
          if (event.seq <= last) continue
          last = event.seq
          attempt = 0
          onEvent(event)
          if (CLOSING.has(event.event_type)) closed = true
        }
      }
    } catch (error) {
      if (signal.aborted) return
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) throw error
    }
    if (closed || signal.aborted) return
    const run = await api.run(runId, projectId).catch(() => null)
    if (run && run.status !== 'running' && run.status !== 'queued' && attempt > 0) return
    await new Promise((resolve) => setTimeout(resolve, Math.min(500 * 2 ** attempt, 5000)))
  }
}
