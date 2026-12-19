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
export function useRun(runId: string) {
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
        lastSeq.current = Math.max(lastSeq.current, event.seq)
        dispatch({ type: 'event', event })
      },
      abort.signal,
    ).catch((error: unknown) => {
      if (!abort.signal.aborted) dispatch({ type: 'error', message: String(error) })
    })
  }, [runId])

  useEffect(() => {
    follow()
    return () => controller.current?.abort()
  }, [follow])

  const decide = useCallback(
    async (approvalId: string, decision: 'approved' | 'rejected', note = '') => {
      await api.decide(approvalId, decision, note)
      follow()
    },
    [follow],
  )

  const cancel = useCallback(async () => {
    await api.cancel(runId)
    follow()
  }, [runId, follow])

  return { state, decide, cancel }
}
