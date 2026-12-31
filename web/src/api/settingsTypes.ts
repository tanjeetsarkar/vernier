// TypeScript mirrors of v2.1 runtime settings, provider catalog, and admin user models.

import type { Role } from './types'

export type ProviderKind =
  | 'openai'
  | 'anthropic'
  | 'gemini'
  | 'openrouter'
  | 'azure'
  | 'openai_compat'

export type ModelCatalogTier = 'fast' | 'deep_research' | 'reasoning' | 'embedding'
export type ExportFormat = 'pdf' | 'docx' | 'markdown' | 'html'
export type ThemePreference = 'light' | 'dark' | 'system'

export interface RuntimeLimitsConfig {
  max_steps: number
  max_tool_calls: number
  max_tokens_per_run: number
  wall_clock_seconds: number
  llm_timeout_seconds: number
  sandbox_timeout_seconds: number
  max_report_slots: number
  default_org_monthly_tokens: number
  default_user_monthly_tokens: number
  default_user_monthly_usd: number
  warn_at_percent: number
  allow_user_model_override: boolean
}

export interface SecuritySettingsConfig {
  plugin_allow_auto_activate_tier_a: boolean
  require_hitl_for_actions: boolean
  reflector_enabled: boolean
  mcp_egress_allowlist: string[]
  ssrf_custom_allowlist: string[]
  ssrf_custom_denylist: string[]
}

export interface ProjectSettingsResponse {
  project_id: string
  active_pack_id: string
  available_packs: { pack_id: string; name: string }[]
  web_search_enabled: boolean
  web_search_configured: boolean
  enabled_skill_ids: string[]
  available_skills: { skill_id: string; name: string; description: string }[]
  budget: {
    project_id: string
    month: string
    tokens_used: number
    monthly_token_budget: number
    percent_used: number
    warn_at_percent: number
    warn: boolean
    exceeded: boolean
  }
}

export interface ProjectSettingsPatch {
  active_pack_id?: string
  web_search_enabled?: boolean
  enabled_skill_ids?: string[]
}

export interface ModelCatalogItem {
  model_id: string
  provider_id: string
  display_name: string
  tier: ModelCatalogTier
  context_window: number
  input_cost_per_1m_usd: number
  output_cost_per_1m_usd: number
  user_selectable: boolean
  supports_vision: boolean
}

export interface LlmProviderPublic {
  provider_id: string
  display_name: string
  kind: ProviderKind
  base_url: string | null
  has_api_key: boolean
  api_key_hint: string | null
  models: ModelCatalogItem[]
  enabled: boolean
  updated_at: string
}

export interface LlmProviderWriteInput {
  provider_id: string
  display_name: string
  kind: ProviderKind
  base_url?: string | null
  api_key?: string | null
  clear_api_key?: boolean
  models: ModelCatalogItem[]
  enabled: boolean
}

export interface ProviderTestResult {
  ok: boolean
  latency_ms: number
  model_count: number
  error: string | null
}

export interface UserPreferences {
  theme: ThemePreference
  default_model_id: string | null
  default_export_format: ExportFormat
  include_fact_check_appendix: boolean
  notifications_enabled: boolean
}

export interface UserBudgetStatus {
  user_id: string
  month: string
  tokens_used: number
  monthly_token_limit: number
  token_percent_used: number
  usd_used: number
  monthly_usd_limit: number
  usd_percent_used: number
  warn_at_percent: number
  warn: boolean
  exceeded: boolean
  exceeded_reason: 'tokens' | 'usd' | null
}

export interface MySettingsResponse {
  user_id: string
  email: string | null
  role: string
  preferences: UserPreferences
  default_model_id: string | null
  user_memory: string
  user_memory_char_limit: number
  budget: UserBudgetStatus
}

export interface MySettingsPatch {
  preferences?: UserPreferences
  default_model_id?: string | null
  update_default_model?: boolean
  user_memory?: string
}

export interface AdminUser {
  user_id: string
  email: string
  role: Role
  disabled: boolean
  monthly_token_limit: number | null
  monthly_usd_limit: number | null
  effective_monthly_token_limit: number
  effective_monthly_usd_limit: number
  default_model_id: string | null
  tokens_used_mtd: number
  usd_used_mtd: number
  created_at: string
  updated_at: string
}

export interface AdminUserCreateInput {
  email: string
  password: string
  role: Role
  monthly_token_limit?: number | null
  monthly_usd_limit?: number | null
  default_model_id?: string | null
}

export interface AdminUserPatchInput {
  role?: Role
  disabled?: boolean
  new_password?: string
  monthly_token_limit?: number | null
  monthly_usd_limit?: number | null
  default_model_id?: string | null
}
