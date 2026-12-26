import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  clearWorkspaceSessionCache,
  getCachedWorkspace,
  getLastProjectId,
  saveCachedWorkspace,
  saveLastProjectId,
  type CachedWorkspaceState,
} from './workspaceSession'

const storage = new Map<string, string>()

const mockLocalStorage = {
  getItem: (key: string) => storage.get(key) ?? null,
  setItem: (key: string, value: string) => {
    storage.set(key, value)
  },
  removeItem: (key: string) => {
    storage.delete(key)
  },
}

beforeEach(() => {
  storage.clear()
  vi.stubGlobal('localStorage', mockLocalStorage)
  clearWorkspaceSessionCache()
})

describe('workspaceSession', () => {
  it('saves and restores independent session state per project across memory and localStorage', () => {
    const a: CachedWorkspaceState = {
      projectId: 'prj_a',
      activeThreadId: 'thr_a',
      stageMode: 'ontology',
      railCollapsed: true,
      reportVersion: 3,
      scrollTop: 420,
      updatedAt: 1000,
    }
    const b: CachedWorkspaceState = {
      projectId: 'prj_b',
      activeThreadId: 'thr_b',
      stageMode: 'data',
      railCollapsed: false,
      reportVersion: 1,
      scrollTop: 0,
      updatedAt: 2000,
    }

    saveCachedWorkspace(a)
    saveCachedWorkspace(b)

    expect(getCachedWorkspace('prj_a')).toEqual(a)
    expect(getCachedWorkspace('prj_b')).toEqual(b)
    expect(getCachedWorkspace('prj_missing')).toBeNull()

    // Confirm values survive a reload (memory cache cleared, read back from localStorage).
    const raw = storage.get('vernier:workspace_sessions:v1')
    expect(raw).toBeTruthy()
    clearWorkspaceSessionCache()
    storage.set('vernier:workspace_sessions:v1', raw!)

    expect(getCachedWorkspace('prj_a')).toEqual(a)
    expect(getCachedWorkspace('prj_b')).toEqual(b)
  })

  it('persists and clears lastProjectId', () => {
    expect(getLastProjectId()).toBeNull()
    saveLastProjectId('prj_b')
    expect(getLastProjectId()).toBe('prj_b')
    clearWorkspaceSessionCache()
    expect(getLastProjectId()).toBeNull()
  })

  it('handles corrupt JSON and throwing localStorage gracefully', () => {
    storage.set('vernier:workspace_sessions:v1', '{not-json')
    expect(getCachedWorkspace('prj_a')).toBeNull()

    vi.stubGlobal('localStorage', {
      getItem: () => {
        throw new Error('storage disabled')
      },
      setItem: () => {
        throw new Error('quota exceeded')
      },
      removeItem: () => {
        throw new Error('storage disabled')
      },
    })

    const state: CachedWorkspaceState = {
      projectId: 'prj_mem',
      activeThreadId: 'thr_1',
      stageMode: 'report',
      railCollapsed: false,
      reportVersion: 2,
      updatedAt: 3000,
    }
    expect(() => saveCachedWorkspace(state)).not.toThrow()
    // Memory cache still serves the saved entry even when localStorage throws.
    expect(getCachedWorkspace('prj_mem')).toEqual(state)
    expect(() => saveLastProjectId('prj_mem')).not.toThrow()
    expect(getLastProjectId()).toBeNull()
  })
})
