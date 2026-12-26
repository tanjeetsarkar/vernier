import type { StageMode } from '../api/reportTypes'

export interface CachedWorkspaceState {
  projectId: string
  activeThreadId: string | null
  stageMode: StageMode
  railCollapsed: boolean
  reportVersion: number | null
  scrollTop?: number
  updatedAt: number
}

const MEMORY_CACHE = new Map<string, CachedWorkspaceState>()
const STORAGE_KEY = 'vernier:workspace_sessions:v1'
const LAST_PROJECT_KEY = 'vernier:last_project_id:v1'

function readAll(): Record<string, CachedWorkspaceState> {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, CachedWorkspaceState>) : {}
  } catch {
    return {}
  }
}

export function getCachedWorkspace(projectId: string): CachedWorkspaceState | null {
  const mem = MEMORY_CACHE.get(projectId)
  if (mem) return mem
  const all = readAll()
  const entry = all[projectId]
  if (!entry || typeof entry !== 'object') return null
  MEMORY_CACHE.set(projectId, entry)
  return entry
}

export function saveCachedWorkspace(state: CachedWorkspaceState): void {
  MEMORY_CACHE.set(state.projectId, state)
  try {
    const all = readAll()
    all[state.projectId] = state
    localStorage.setItem(STORAGE_KEY, JSON.stringify(all))
  } catch {
    // ignore storage quota or disabled storage errors
  }
}

export function getLastProjectId(): string | null {
  try {
    const value = localStorage.getItem(LAST_PROJECT_KEY)
    return value && value.trim() ? value.trim() : null
  } catch {
    return null
  }
}

export function saveLastProjectId(projectId: string): void {
  try {
    localStorage.setItem(LAST_PROJECT_KEY, projectId)
  } catch {
    // ignore storage quota or disabled storage errors
  }
}

export function clearWorkspaceSessionCache(): void {
  MEMORY_CACHE.clear()
  try {
    localStorage.removeItem(STORAGE_KEY)
    localStorage.removeItem(LAST_PROJECT_KEY)
  } catch {
    // ignore disabled storage errors
  }
}
