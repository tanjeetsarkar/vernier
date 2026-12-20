import { useCallback, useRef, useState } from 'react'

import { api } from '../api/client'
import type { Playbook } from '../api/learningTypes'
import type { Run, Thread } from '../api/types'

export interface RunEntry {
  id: string
  prompt: string
}

export function useProjectThread(projectId: string, onStarted: (run: RunEntry) => void) {
  const thread = useRef<Thread | null>(null)
  const [prompt, setPrompt] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const pending = useRef(false)

  const start = useCallback(async (title: string, launch: (threadId: string) => Promise<Run>) => {
    if (pending.current) throw new Error('Wait for the current run to start, then try again.')
    pending.current = true
    setBusy(true)
    setError(null)
    try {
      const current = thread.current ?? await api.createThread(title.slice(0, 120), projectId)
      thread.current = current
      const run = await launch(current.id)
      onStarted({ id: run.id, prompt: run.prompt || title })
    } finally {
      pending.current = false
      setBusy(false)
    }
  }, [onStarted, projectId])

  const ask = async (text: string) => {
    const question = text.trim()
    if (!question || pending.current) return
    try {
      await start(question, (id) => api.startRun(id, question, projectId))
      setPrompt((value) => (value === prompt ? '' : value))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  const runPlaybook = useCallback(
    (playbook: Playbook) => start(playbook.name, (id) => api.runPlaybook(playbook.id, id, projectId)),
    [start, projectId],
  )

  return { prompt, setPrompt, busy, error, ask, runPlaybook }
}
