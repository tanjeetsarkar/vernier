import { useCallback, useRef, useState } from 'react'

import { ApiError, api } from '../api/client'
import type { Playbook } from '../api/learningTypes'
import type { Run } from '../api/types'

export interface RunEntry {
  id: string
  prompt: string
  threadId?: string
}

export function useProjectThread(projectId: string, onStarted: (run: RunEntry) => void) {
  const threadIdRef = useRef<string | null>(null)
  const [prompt, setPrompt] = useState('')
  const [modelId, setModelId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [errorStatus, setErrorStatus] = useState<number | null>(null)
  const pending = useRef(false)

  const setThreadId = useCallback((id: string | null) => {
    threadIdRef.current = id
  }, [])

  const start = useCallback(async (title: string, launch: (threadId: string) => Promise<Run>) => {
    if (pending.current) throw new Error('Wait for the current run to start, then try again.')
    pending.current = true
    setBusy(true)
    setError(null)
    setErrorStatus(null)
    try {
      const currentId = threadIdRef.current ?? (await api.createThread(title.slice(0, 120), projectId)).id
      threadIdRef.current = currentId
      const run = await launch(currentId)
      onStarted({ id: run.id, prompt: run.prompt || title, threadId: currentId })
    } finally {
      pending.current = false
      setBusy(false)
    }
  }, [onStarted, projectId])

  const ask = async (text: string, overrideModelId?: string) => {
    const question = text.trim()
    if (!question || pending.current) return
    const chosen = (overrideModelId ?? modelId).trim() || undefined
    try {
      await start(question, (id) => api.startRun(id, question, projectId, chosen))
      setPrompt((value) => (value === prompt ? '' : value))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setErrorStatus(e instanceof ApiError ? e.status : null)
    }
  }

  const runPlaybook = useCallback(
    (playbook: Playbook) => start(playbook.name, (id) => api.runPlaybook(playbook.id, id, projectId)),
    [start, projectId],
  )

  return { prompt, setPrompt, modelId, setModelId, busy, error, errorStatus, ask, runPlaybook, setThreadId }
}
