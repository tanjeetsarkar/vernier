// Thin HTTP + SSE client for the omni-bi API. No business logic lives here.

import type {
  BoardEntity, CanvasPosition, CanvasView, EntityInput, EntityLink, EvidenceCandidate, EvidenceDocument,
  LinkInput, ManualClipResponse, ResolutionJudgement, Statement, TransformJob,
} from './investigationTypes'
import type { AdaptationRecord, AdaptationStatus, Playbook, SourceTelemetry } from './learningTypes'
import type {
  BlockProvenanceResponse,
  CustomPackCreateInput,
  ExtensionsCatalogResponse,
  LivingReport,
  McpTestRequest,
  McpTestResponse,
  OntologyExpandResponse,
  OntologySubgraphResponse,
  PackUpdateInput,
  ProjectSessionState,
  ProjectSessionStatePatch,
  ReportBlueprint,
  ReportBlueprintUpdateRequest,
  ReportExportFormat,
  ReportVersionDiff,
  ReportVersionSummary,
  ResearchPack,
} from './reportTypes'
import type {
  AdminUser,
  AdminUserCreateInput,
  AdminUserPatchInput,
  LlmProviderPublic,
  LlmProviderWriteInput,
  ModelCatalogItem,
  MySettingsPatch,
  MySettingsResponse,
  ProjectSettingsPatch,
  ProjectSettingsResponse,
  ProviderTestResult,
  RuntimeLimitsConfig,
  SecuritySettingsConfig,
} from './settingsTypes'
import type {
  PluginInstallResponse,
  PluginRecord,
  ScopeKind,
  SkillAuthorRequest,
  SkillAuthorResponse,
  SkillCommandSpec,
  SkillDiffResponse,
  SkillDryRunResponse,
  SkillSpec,
  UnifiedSkillsCatalogResponse,
} from './skillTypes'
import type {
  ApprovalRequest,
  AuditEvent,
  AuthMe,
  BudgetStatus,
  Dataset,
  DatasetPreview,
  Decision,
  DecisionDetail,
  DecisionOutcome,
  DlqRecord,
  DlqReplayEnqueueResponse,
  DocumentSummary,
  IngestResponse,
  PipelineRun,
  PipelineSyncResponse,
  PluginInfo,
  ProjectPatch,
  ProjectStatus,
  ProjectSummary,
  Run,
  RunEvent,
  SemanticEntry,
  SemanticEntryInput,
  SourceDigest,
  StarterPackLaunchResponse,
  StarterPackSummary,
  StarterState,
  Thread,
  UsageSummary,
  ViewSpec,
  Watch,
  WatchCreate,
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
  projectState: (id: string) =>
    request<ProjectSessionState>('GET', `${projectPath(id)}/state`),
  patchProjectState: (id: string, patch: ProjectSessionStatePatch) =>
    request<ProjectSessionState>('PATCH', `${projectPath(id)}/state`, patch),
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
  datasetPreview: (dsId: string, projectId?: string, limit = 100) =>
    request<DatasetPreview>('GET', scoped(`/v1/datasets/${encodeURIComponent(dsId)}/preview?limit=${limit}`, projectId)),
  documents: (projectId?: string) => request<DocumentSummary[]>('GET', scoped('/v1/documents', projectId)),
  approvals: (projectId?: string, status?: 'pending' | 'approved' | 'rejected', runId?: string) => {
    const params = new URLSearchParams()
    if (projectId) params.set('project_id', projectId)
    if (status) params.set('status', status)
    if (runId) params.set('run_id', runId)
    const qs = params.toString()
    return request<ApprovalRequest[]>('GET', `/v1/approvals${qs ? `?${qs}` : ''}`)
  },
  pipelineRuns: (projectId?: string, sourceId?: string, limit = 50) => {
    const params = new URLSearchParams({ limit: String(limit) })
    if (projectId) params.set('project_id', projectId)
    if (sourceId) params.set('source_id', sourceId)
    return request<PipelineRun[]>('GET', `/v1/pipelines/runs?${params.toString()}`)
  },
  syncPipeline: (
    sourceId: string,
    projectId: string,
    body?: { ingestor_name?: string; params?: Record<string, unknown>; idempotency_key?: string },
  ) =>
    request<PipelineSyncResponse>('POST', `/v1/pipelines/${encodeURIComponent(sourceId)}/sync`, {
      project_id: projectId,
      ...body,
    }),
  dlqRecords: (sourceId?: string, replayed?: boolean, limit = 100) => {
    const params = new URLSearchParams({ limit: String(limit) })
    if (sourceId) params.set('source_id', sourceId)
    if (replayed !== undefined) params.set('replayed', String(replayed))
    return request<DlqRecord[]>('GET', `/v1/pipelines/dlq?${params.toString()}`)
  },
  replayDlq: (dlqId: string, projectId: string) =>
    request<DlqReplayEnqueueResponse>(
      'POST',
      scoped(`/v1/pipelines/dlq/${encodeURIComponent(dlqId)}/replay`, projectId),
    ),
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
  startRun: (threadId: string, prompt: string, projectId?: string, modelId?: string) =>
    request<Run>('POST', scoped(`/v1/threads/${threadId}/runs`, projectId), {
      prompt,
      ...(modelId ? { model_id: modelId } : {}),
    }),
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
  watches: (projectId: string, decisionId?: string) => {
    const params = new URLSearchParams({ project_id: projectId })
    if (decisionId) params.set('decision_id', decisionId)
    return request<Watch[]>('GET', `/v1/watches?${params.toString()}`)
  },
  createWatch: (body: WatchCreate, projectId: string) =>
    request<Watch>('POST', scoped('/v1/watches', projectId), body),
  patchWatch: (watchId: string, patch: Partial<Pick<Watch, 'name' | 'cron_expr' | 'enabled'>>, projectId: string) =>
    request<Watch>('PATCH', scoped(`/v1/watches/${encodeURIComponent(watchId)}`, projectId), patch),
  deleteWatch: (watchId: string, projectId: string) =>
    request<void>('DELETE', scoped(`/v1/watches/${encodeURIComponent(watchId)}`, projectId)),
  runWatch: (watchId: string, projectId: string) =>
    request<{ watch_id: string; job_id: string; status: string }>(
      'POST',
      scoped(`/v1/watches/${encodeURIComponent(watchId)}/run`, projectId),
    ),
  projectReport: (projectId: string, version?: number) =>
    request<LivingReport>(
      'GET',
      `${projectPath(projectId)}/report${version !== undefined ? `?version=${version}` : ''}`,
    ),
  reportVersions: (projectId: string) =>
    request<ReportVersionSummary[]>('GET', `${projectPath(projectId)}/report/versions`),
  reportBlueprint: (projectId: string) =>
    request<ReportBlueprint>('GET', `${projectPath(projectId)}/report/blueprint`),
  updateReportBlueprint: (projectId: string, body: ReportBlueprintUpdateRequest) =>
    request<ReportBlueprint>('PUT', `${projectPath(projectId)}/report/blueprint`, body),
  reportDiffs: (projectId: string, limit = 30) =>
    request<ReportVersionDiff[]>('GET', `${projectPath(projectId)}/report/diffs?limit=${limit}`),
  reportDiff: (projectId: string, fromVersion?: number, toVersion?: number) => {
    const params = new URLSearchParams()
    if (fromVersion !== undefined) params.set('from_version', String(fromVersion))
    if (toVersion !== undefined) params.set('to_version', String(toVersion))
    const qs = params.toString()
    return request<ReportVersionDiff>('GET', `${projectPath(projectId)}/report/diff${qs ? `?${qs}` : ''}`)
  },
  applyLockedSuggestion: (projectId: string, diffId: string, slotId: string) =>
    request<LivingReport>(
      'POST',
      `${projectPath(projectId)}/report/diffs/${encodeURIComponent(diffId)}/suggestions/${encodeURIComponent(slotId)}/apply`,
    ),
  dismissLockedSuggestion: (projectId: string, diffId: string, slotId: string) =>
    request<ReportVersionDiff>(
      'POST',
      `${projectPath(projectId)}/report/diffs/${encodeURIComponent(diffId)}/suggestions/${encodeURIComponent(slotId)}/dismiss`,
    ),
  blockProvenance: (projectId: string, blockId: string) =>
    request<BlockProvenanceResponse>(
      'GET',
      `${projectPath(projectId)}/report/blocks/${encodeURIComponent(blockId)}/provenance`,
    ),
  exportReport: async (
    projectId: string,
    format: ReportExportFormat,
    opts?: { version?: number; includeFactCheckAppendix?: boolean },
  ): Promise<{ blob: Blob; filename: string; contentType: string }> => {
    const payload: Record<string, unknown> = {
      format,
      include_fact_check_appendix: opts?.includeFactCheckAppendix ?? true,
    }
    if (opts?.version !== undefined) payload.version = opts.version
    const response = await fetch(`${projectPath(projectId)}/report/export`, {
      method: 'POST',
      headers: headers({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(payload),
    })
    if (!response.ok) {
      const msg = (await response.text().catch(() => '')) || response.statusText
      throw new ApiError(response.status, msg)
    }
    const disp = response.headers.get('content-disposition') ?? ''
    const match = disp.match(/filename="([^"]+)"/)
    const extMap: Record<ReportExportFormat, string> = {
      pdf: 'pdf',
      docx: 'docx',
      html: 'html',
      markdown: 'md',
    }
    const fallbackType: Record<ReportExportFormat, string> = {
      pdf: 'application/pdf',
      docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
      html: 'text/html',
      markdown: 'text/markdown',
    }
    return {
      blob: await response.blob(),
      filename: match?.[1] ?? `report.${extMap[format]}`,
      contentType: response.headers.get('content-type') ?? fallbackType[format],
    }
  },
  projectOntology: (
    projectId: string,
    opts?: { limit?: number; types?: string[]; focalNodeId?: string; includeCrossProject?: boolean },
  ) => {
    const params = new URLSearchParams()
    if (opts?.limit !== undefined) params.set('limit', String(opts.limit))
    if (opts?.types?.length) params.set('types', opts.types.join(','))
    if (opts?.focalNodeId) params.set('focal_node_id', opts.focalNodeId)
    if (opts?.includeCrossProject) params.set('include_cross_project', 'true')
    const qs = params.toString()
    return request<OntologySubgraphResponse>(
      'GET',
      `${projectPath(projectId)}/ontology${qs ? `?${qs}` : ''}`,
    )
  },
  expandOntologyNode: (projectId: string, nodeId: string, threadId?: string) =>
    request<OntologyExpandResponse>(
      'POST',
      `${projectPath(projectId)}/ontology/${encodeURIComponent(nodeId)}/expand`,
      threadId ? { thread_id: threadId } : {},
    ),
  extensions: () => request<ExtensionsCatalogResponse>('GET', '/v1/extensions'),
  updatePack: (packId: string, patch: PackUpdateInput) =>
    request<ResearchPack>('PUT', `/v1/extensions/packs/${encodeURIComponent(packId)}`, patch),
  createCustomPack: (body: CustomPackCreateInput) =>
    request<ResearchPack>('POST', '/v1/extensions/packs', body),
  testMcpServer: (body: McpTestRequest) =>
    request<McpTestResponse>('POST', '/v1/extensions/mcp/test', body),
  skillsCatalog: (projectId: string) =>
    request<UnifiedSkillsCatalogResponse>('GET', scoped('/v1/skills/catalog', projectId)),
  installedPlugins: (projectId: string) =>
    request<PluginRecord[]>('GET', scoped('/v1/plugins/installed', projectId)),
  installPluginZip: async (
    file: File,
    opts: { scope?: ScopeKind; projectId?: string; autoEnable?: boolean } = {},
  ): Promise<PluginInstallResponse> => {
    const form = new FormData()
    form.append('file', file)
    form.append('scope', opts.scope ?? 'project')
    if (opts.projectId) form.append('project_id', opts.projectId)
    if (opts.autoEnable) form.append('auto_enable', 'true')
    const response = await fetch('/v1/plugins/install', {
      method: 'POST',
      headers: headers(),
      body: form,
    })
    if (!response.ok) throw new ApiError(response.status, await response.text())
    return (await response.json()) as PluginInstallResponse
  },
  installPluginRemote: (body: {
    source_type?: 'git' | 'zip' | 'hub' | 'agentskills'
    url_or_slug: string
    ref?: string
    scope?: ScopeKind
    project_id?: string
    auto_enable?: boolean
  }) => request<PluginInstallResponse>('POST', '/v1/plugins/install', body),
  approvePlugin: (pluginId: string) =>
    request<PluginRecord>('POST', `/v1/plugins/${encodeURIComponent(pluginId)}/approve`),
  disablePlugin: (pluginId: string) =>
    request<PluginRecord>('POST', `/v1/plugins/${encodeURIComponent(pluginId)}/disable`),
  rollbackPlugin: (pluginId: string, bundleSha256: string) =>
    request<PluginRecord>('POST', `/v1/plugins/${encodeURIComponent(pluginId)}/rollback`, {
      bundle_sha256: bundleSha256,
    }),
  deletePlugin: async (pluginId: string): Promise<void> => {
    const response = await fetch(`/v1/plugins/installed/${encodeURIComponent(pluginId)}`, {
      method: 'DELETE',
      headers: headers(),
    })
    if (!response.ok) throw new ApiError(response.status, await response.text())
  },
  skills: (projectId: string) =>
    request<SkillSpec[]>('GET', scoped('/v1/skills', projectId)),
  skillCommands: (projectId: string) =>
    request<SkillCommandSpec[]>('GET', scoped('/v1/skills/commands', projectId)),
  skillDiff: (pluginId: string, projectId: string) =>
    request<SkillDiffResponse>(
      'GET',
      scoped(`/v1/plugins/installed/${encodeURIComponent(pluginId)}/diff`, projectId),
    ),
  authMe: (projectId?: string) => request<AuthMe>('GET', scoped('/v1/auth/me', projectId)),
  projectUsage: (projectId: string, month?: string) => {
    const qs = month ? `?month=${encodeURIComponent(month)}` : ''
    return request<BudgetStatus>('GET', `${projectPath(projectId)}/usage${qs}`)
  },
  adminAudit: (params?: { action?: string; actorId?: string; projectId?: string; limit?: number }) => {
    const qs = new URLSearchParams()
    if (params?.action) qs.set('action', params.action)
    if (params?.actorId) qs.set('actor_id', params.actorId)
    if (params?.projectId) qs.set('project_id', params.projectId)
    if (params?.limit) qs.set('limit', String(params.limit))
    const suffix = qs.toString()
    return request<AuditEvent[]>('GET', `/v1/admin/audit${suffix ? `?${suffix}` : ''}`)
  },
  adminAuditExport: async (format: 'jsonl' | 'csv', limit = 500): Promise<string> => {
    const response = await fetch(`/v1/admin/audit?format=${format}&limit=${limit}`, {
      headers: headers(),
    })
    if (!response.ok) throw new ApiError(response.status, response.statusText)
    return await response.text()
  },
  adminUsage: (month?: string, projectId?: string) => {
    const qs = new URLSearchParams()
    if (month) qs.set('month', month)
    if (projectId) qs.set('project_id', projectId)
    const suffix = qs.toString()
    return request<UsageSummary>('GET', `/v1/admin/usage${suffix ? `?${suffix}` : ''}`)
  },
  mySettings: () => request<MySettingsResponse>('GET', '/v1/settings/me'),
  updateMySettings: (patch: MySettingsPatch) =>
    request<MySettingsResponse>('PATCH', '/v1/settings/me', patch),
  availableModels: () => request<ModelCatalogItem[]>('GET', '/v1/models/available'),
  adminLimits: () => request<RuntimeLimitsConfig>('GET', '/v1/admin/settings/limits'),
  updateAdminLimits: (limits: RuntimeLimitsConfig) =>
    request<RuntimeLimitsConfig>('PUT', '/v1/admin/settings/limits', limits),
  adminProviders: () => request<LlmProviderPublic[]>('GET', '/v1/admin/providers'),
  createAdminProvider: (input: LlmProviderWriteInput) =>
    request<LlmProviderPublic>('POST', '/v1/admin/providers', input),
  updateAdminProvider: (providerId: string, input: LlmProviderWriteInput) =>
    request<LlmProviderPublic>(
      'PUT',
      `/v1/admin/providers/${encodeURIComponent(providerId)}`,
      input,
    ),
  deleteAdminProvider: (providerId: string) =>
    request<void>('DELETE', `/v1/admin/providers/${encodeURIComponent(providerId)}`),
  testAdminProvider: (providerId: string) =>
    request<ProviderTestResult>(
      'POST',
      `/v1/admin/providers/${encodeURIComponent(providerId)}/test`,
    ),
  adminUsers: (month?: string) =>
    request<AdminUser[]>('GET', `/v1/admin/users${month ? `?month=${encodeURIComponent(month)}` : ''}`),
  createAdminUser: (input: AdminUserCreateInput) =>
    request<AdminUser>('POST', '/v1/admin/users', input),
  updateAdminUser: (userId: string, patch: AdminUserPatchInput) =>
    request<AdminUser>('PATCH', `/v1/admin/users/${encodeURIComponent(userId)}`, patch),
  projectSettings: (projectId: string) =>
    request<ProjectSettingsResponse>('GET', `/v1/settings/projects/${encodeURIComponent(projectId)}`),
  updateProjectSettings: (projectId: string, patch: ProjectSettingsPatch) =>
    request<ProjectSettingsResponse>('PATCH', `/v1/settings/projects/${encodeURIComponent(projectId)}`, patch),
  adminSecuritySettings: () =>
    request<SecuritySettingsConfig>('GET', '/v1/admin/settings/security'),
  updateAdminSecuritySettings: (cfg: SecuritySettingsConfig) =>
    request<SecuritySettingsConfig>('PUT', '/v1/admin/settings/security', cfg),
  authorSkill: (input: SkillAuthorRequest) =>
    request<SkillAuthorResponse>('POST', '/v1/skills/author', input),
  dryRunSkill: (input: Omit<SkillAuthorRequest, 'scope' | 'project_id' | 'version'>) =>
    request<SkillDryRunResponse>('POST', '/v1/skills/dry-run', input),
  starterPacks: () => request<StarterPackSummary[]>('GET', '/v1/onboarding/starter-packs'),
  launchStarterPack: (packId: string, projectName?: string) =>
    request<StarterPackLaunchResponse>(
      'POST',
      `/v1/onboarding/starter-packs/${encodeURIComponent(packId)}/launch`,
      projectName ? { project_name: projectName } : {},
    ),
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
