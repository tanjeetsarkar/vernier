import { useCallback, useEffect, useReducer, useRef } from 'react'

import { api, followRun } from '../api/client'
import type { RunEvent } from '../api/types'
import { emptyRun, reduceEvent, type RunView } from './timeline'

type Action = { type: 'event'; event: RunEvent } | { type: 'error'; message: string }

function reducer(state: RunView, action: Action): RunView {
  if (action.type === 'error') return { ...state, error: action.message }
  return reduceEvent(state, action.event)
}

/**
 * Live state of one run. Subscribes to the SSE stream (with replay), and re-subscribes after an
 * approval decision because the server closes the stream while a run waits for the user.
 */
export function useRun(runId: string, projectId?: string) {
  const [state, dispatch] = useReducer(reducer, undefined, emptyRun)
  const lastSeq = useRef(0)
  const controller = useRef<AbortController | null>(null)

  const follow = useCallback(() => {
    controller.current?.abort()
    const abort = new AbortController()
    controller.current = abort
    followRun(
      runId,
      lastSeq.current,
      (event) => {
        if (abort.signal.aborted) return
        lastSeq.current = Math.max(lastSeq.current, event.seq)
        dispatch({ type: 'event', event })
      },
      abort.signal,
      projectId,
    ).catch((error: unknown) => {
      if (!abort.signal.aborted) dispatch({ type: 'error', message: String(error) })
    })
  }, [runId, projectId])

  useEffect(() => {
    follow()
    return () => {
      controller.current?.abort()
      controller.current = null
    }
  }, [follow])

  const decide = useCallback(
    async (approvalId: string, decision: 'approved' | 'rejected', note = '') => {
      await api.decide(approvalId, decision, note, projectId)
      if (controller.current) follow()
    },
    [follow, projectId],
  )

  const cancel = useCallback(async () => {
    try {
      await api.cancel(runId, projectId)
      if (controller.current) follow()
    } catch (e) {
      dispatch({ type: 'error', message: String(e) })
    }
  }, [runId, follow, projectId])

  return { state, decide, cancel }
}

export type RunSession = ReturnType<typeof useRun>
