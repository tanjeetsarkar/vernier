// Thin HTTP + SSE client for the omni-bi API. No business logic lives here.

import type {
  ApprovalRequest,
  Dataset,
  Decision,
  DecisionDetail,
  DocumentSummary,
  IngestResponse,
  PluginInfo,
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

export const api = {
  workspace: () => request<WorkspaceStatus>('GET', '/v1/workspace'),
  setWebSearch: (enabled: boolean) =>
    request<WorkspaceStatus>('PUT', '/v1/workspace/settings', { web_search_enabled: enabled }),
  datasets: () => request<Dataset[]>('GET', '/v1/datasets'),
  documents: () => request<DocumentSummary[]>('GET', '/v1/documents'),
  plugins: () => request<PluginInfo[]>('GET', '/v1/plugins'),
  ingest: (plugin: string, params: Record<string, unknown>) =>
    request<IngestResponse>('POST', '/v1/ingest', { plugin, params }),
  upload: (file: File, plugin: string) => {
    const form = new FormData()
    form.append('file', file)
    form.append('plugin', plugin)
    return request<IngestResponse>('POST', '/v1/ingest/upload', form)
  },
  createThread: (title: string) => request<Thread>('POST', '/v1/threads', { title }),
  startRun: (threadId: string, prompt: string) =>
    request<Run>('POST', `/v1/threads/${threadId}/runs`, { prompt }),
  run: (runId: string) => request<Run>('GET', `/v1/runs/${runId}`),
  cancel: (runId: string) => request<Run>('POST', `/v1/runs/${runId}/cancel`),
  runViews: (runId: string) => request<ViewSpec[]>('GET', `/v1/runs/${runId}/views`),
  decide: (approvalId: string, decision: 'approved' | 'rejected', note = '') =>
    request<ApprovalRequest>('POST', `/v1/approvals/${approvalId}/decide`, { decision, note }),
  decisions: () => request<Decision[]>('GET', '/v1/decisions'),
  decision: (id: string) => request<DecisionDetail>('GET', `/v1/decisions/${id}`),
  semantic: () => request<SemanticEntry[]>('GET', '/v1/semantic'),
  createSemantic: (entry: SemanticEntryInput) => request<SemanticEntry>('POST', '/v1/semantic', entry),
  updateSemantic: (id: string, patch: Partial<SemanticEntryInput>) =>
    request<SemanticEntry>('PATCH', `/v1/semantic/${id}`, patch),
  deleteSemantic: (id: string) => request<void>('DELETE', `/v1/semantic/${id}`),
  starterState: () => request<StarterState>('GET', '/v1/workspace/starter-state'),
  digest: (sourceId: string) => request<SourceDigest>('GET', `/v1/sources/${sourceId}/digest`),
  endorseRun: (runId: string, name?: string) =>
    request<SemanticEntry>('POST', `/v1/runs/${runId}/endorse`, name ? { name } : {}),
}

/** Split an SSE byte stream into complete `data:` payloads; returns the unconsumed remainder. */
export function parseSseChunk(buffer: string): { events: RunEvent[]; rest: string } {
  const frames = buffer.split('\n\n')
  const rest = frames.pop() ?? ''
  const events: RunEvent[] = []
  for (const frame of frames) {
    const data = frame
      .split('\n')
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n')
    if (data) events.push(JSON.parse(data) as RunEvent)
  }
  return { events, rest }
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
): Promise<void> {
  let last = afterSeq
  for (let attempt = 0; !signal.aborted; attempt++) {
    let closed = false
    try {
      const response = await fetch(`/v1/runs/${runId}/stream?after=${last}`, {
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
    if (closed) return
    const run = await api.run(runId).catch(() => null)
    if (run && run.status !== 'running' && run.status !== 'queued' && attempt > 0) return
    await new Promise((resolve) => setTimeout(resolve, Math.min(500 * 2 ** attempt, 5000)))
  }
}
