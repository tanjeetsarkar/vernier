import { useCallback, useEffect, useReducer, useRef } from 'react'

import { api, followRun } from '../api/client'
import type { RunEvent, ViewSpec } from '../api/types'
import { emptyRun, mergeViews, reduceEvent, type RunView } from './timeline'

type Action =
  | { type: 'event'; event: RunEvent }
  | { type: 'views'; views: ViewSpec[] }
  | { type: 'error'; message: string }

function reducer(state: RunView, action: Action): RunView {
  if (action.type === 'error') return { ...state, error: action.message }
  if (action.type === 'views') return mergeViews(state, action.views)
  return reduceEvent(state, action.event)
}

/**
 * Live state of one run. Subscribes to the SSE stream (with replay), hydrates synthesized
 * fallback views emitted via `view_created`, and re-subscribes after an approval decision
 * because the server closes the stream while a run waits for the user.
 */
export function useRun(runId: string, projectId?: string) {
  const [state, dispatch] = useReducer(reducer, undefined, emptyRun)
  const lastSeq = useRef(0)
  const controller = useRef<AbortController | null>(null)
  const hydratedViews = useRef(new Set<string>())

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
        const shouldHydrate =
          event.event_type === 'view_created' && Boolean(event.payload.synthesized)
        if (shouldHydrate) {
          const viewId = typeof event.payload.view_id === 'string' ? event.payload.view_id : ''
          if (viewId && !hydratedViews.current.has(viewId)) {
            hydratedViews.current.add(viewId)
            void api
              .runViews(runId, projectId)
              .then((views) => {
                if (!abort.signal.aborted) dispatch({ type: 'views', views })
              })
              .catch(() => {
                hydratedViews.current.delete(viewId)
              })
          }
        }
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
