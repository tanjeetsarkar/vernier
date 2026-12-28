export type TrustTier = 'tier_a_declarative' | 'tier_b_sandbox' | 'tier_c_mcp'
export type PluginSourceType = 'git' | 'zip' | 'hub' | 'builtin' | 'learned'
export type PluginStatus = 'draft' | 'active' | 'disabled' | 'deprecated'
export type SkillOrigin = 'builtin' | 'installed' | 'learned'
export type SkillStatus = 'draft' | 'active' | 'deprecated'
export type ScopeKind = 'global' | 'project'

export interface PluginManifest {
  plugin_id: string
  display_name: string
  version: string
  description: string
  source_type: PluginSourceType
  source_uri: string | null
  trust_tier: TrustTier
  skills: string[]
  commands: string[]
  agents: string[]
  has_scripts: boolean
  has_hooks: boolean
  has_mcp: boolean
  raw_manifest: Record<string, unknown>
}

export interface PluginRecord {
  plugin_id: string
  display_name: string
  source_type: PluginSourceType
  source_uri: string | null
  active_version: string
  active_sha256: string
  trust_tier: TrustTier
  status: PluginStatus
  scope: ScopeKind
  project_id: string | null
  manifest: PluginManifest
  approved_by: string | null
  approved_at: string | null
  created_at: string
  updated_at: string
}

export interface SkillSpec {
  skill_id: string
  plugin_id: string
  name: string
  description: string
  version: string
  bundle_sha256: string
  allowed_tools: string[]
  has_scripts: boolean
  has_hooks: boolean
  origin: SkillOrigin
  status: SkillStatus
  scope: ScopeKind
  project_id: string | null
  skill_md: string
  resources: string[]
}

export interface SkillVersion {
  skill_id: string
  version: string
  bundle_sha256: string
  status: SkillStatus
  updated_at: string
}

export interface SkillCommandSpec {
  command_id: string
  plugin_id: string
  name: string
  description: string
  argument_hint: string
  template_md: string
}

export interface SkillDiffResponse {
  plugin_id: string
  skill_id: string
  origin: SkillOrigin
  status: PluginStatus
  base_md: string
  proposed_md: string
  unified_diff: string
  trigger: string
  evidence_run_ids: string[]
  versions: SkillVersion[]
}

export interface PluginInstallResponse {
  plugin: PluginRecord
  skills: SkillSpec[]
  warnings: string[]
  bundle_uri: string
}

export interface UnifiedSkillsCatalogResponse {
  builtin_skills: SkillSpec[]
  installed_plugins: PluginRecord[]
  active_skills: SkillSpec[]
  draft_skills: SkillSpec[]
  commands: SkillCommandSpec[]
}

export type BatchJobType = 'bulk_ingest' | 'bulk_research' | 'bulk_transform'
export type BatchJobStatus =
  | 'queued'
  | 'running'
  | 'completed'
  | 'partial_failed'
  | 'failed'
  | 'cancelled'
export type SubJobStatus = 'queued' | 'running' | 'completed' | 'failed' | 'dlq'

export interface BatchJob {
  batch_id: string
  project_id: string
  created_by: string
  job_type: BatchJobType
  status: BatchJobStatus
  total_items: number
  completed_items: number
  failed_items: number
  max_in_flight: number
  idempotency_key: string
  created_at: string
  updated_at: string
}

export interface SubJob {
  item_id: string
  batch_id: string
  item_index: number
  payload_json: Record<string, unknown>
  status: SubJobStatus
  attempts: number
  max_retries: number
  run_id: string | null
  result_json: Record<string, unknown> | null
  error: string | null
  updated_at: string
}

export interface BatchJobCounts {
  queued: number
  running: number
  completed: number
  failed: number
  dlq: number
}

export interface BatchJobDetail {
  batch: BatchJob
  counts: BatchJobCounts
  items: SubJob[]
}
