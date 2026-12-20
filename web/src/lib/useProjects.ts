import { useCallback, useEffect, useRef, useState } from 'react'

import { api } from '../api/client'
import { DEFAULT_PROJECT_ID, type ProjectPatch, type ProjectSummary } from '../api/types'

export function useProjects() {
  const [selection, setSelection] = useState({ id: DEFAULT_PROJECT_ID, visited: [DEFAULT_PROJECT_ID] })
  const [projects, setProjects] = useState<ProjectSummary[]>([])
  const [listError, setListError] = useState<string | null>(null)
  const [createError, setCreateError] = useState<string | null>(null)
  const [patchErrors, setPatchErrors] = useState<Record<string, string | undefined>>({})
  const [creating, setCreating] = useState(false)
  const [saving, setSaving] = useState<Record<string, ProjectPatch | undefined>>({})
  const latestList = useRef(0)
  const selectionVersion = useRef(0)
  const pendingPatches = useRef(new Map<string, ProjectPatch>())

  const refresh = useCallback(() => {
    const version = ++latestList.current
    return api.projects().then(
      (result) => {
        if (version !== latestList.current) return
        setProjects(result)
        setListError(null)
      },
      (e: unknown) => { if (version === latestList.current) setListError(String(e)) },
    )
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const select = (id: string) => {
    selectionVersion.current++
    setSelection((prev) => ({ id, visited: prev.visited.includes(id) ? prev.visited : [...prev.visited, id] }))
  }

  const publish = (project: ProjectSummary) => {
    setProjects((prev) => [project, ...prev.filter((p) => p.id !== project.id)])
    void refresh()
  }

  const create = async () => {
    if (creating) return
    const version = selectionVersion.current
    setCreating(true)
    setCreateError(null)
    try {
      const project = await api.createProject()
      publish(project)
      // A user selection made while POST was in flight takes precedence.
      if (version === selectionVersion.current) select(project.id)
    } catch (e) {
      setCreateError(String(e))
    } finally {
      setCreating(false)
    }
  }

  const patch = async (id: string, change: ProjectPatch) => {
    const pending = pendingPatches.current
    if (pending.has(id)) return false
    pending.set(id, change)
    setSaving(Object.fromEntries(pending))
    setPatchErrors((prev) => ({ ...prev, [id]: undefined }))
    try {
      publish(await api.patchProject(id, change))
      return true
    } catch (e) {
      setPatchErrors((prev) => ({ ...prev, [id]: String(e) }))
      return false
    } finally {
      pending.delete(id)
      setSaving(Object.fromEntries(pending))
    }
  }

  return {
    id: selection.id,
    visited: selection.visited,
    projects: projects.map((p) => {
      const checked = saving[p.id]?.include_global_knowledge
      return checked === undefined ? p : { ...p, include_global_knowledge: checked }
    }),
    creating,
    saving: saving[selection.id] !== undefined,
    error: patchErrors[selection.id] ?? createError ?? listError,
    select,
    refresh,
    create,
    patch,
  }
}
