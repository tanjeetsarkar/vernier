import { useLayoutEffect, useRef, useState } from 'react'

import type { BoardLayoutMessage, BoardLayoutReply, BoardLayoutRequest, BoardLayoutResult } from './boardLayoutTypes'

type LayoutState = {
  request: BoardLayoutRequest
  result?: BoardLayoutResult
  error?: string
}

export function useBoardLayout(request: BoardLayoutRequest) {
  const [current, setCurrent] = useState<LayoutState>()
  const [previous, setPrevious] = useState<LayoutState>()
  const worker = useRef<Worker | null>(null)
  const lastId = useRef(0)
  useLayoutEffect(() => {
    try {
      worker.current = new Worker(new URL('./elkWorker.ts', import.meta.url), { type: 'module' })
    } catch {
      worker.current = null
    }
    return () => {
      worker.current?.terminate()
      worker.current = null
    }
  }, [])
  useLayoutEffect(() => {
    if (!request.nodes.length) return
    const instance = worker.current
    if (!instance) {
      setCurrent({ request, error: 'This browser cannot start the layout worker.' })
      return
    }
    const id = ++lastId.current
    let active = true
    function onMessage({ data }: MessageEvent<BoardLayoutReply>) {
      if (!active || data.id !== id) return
      if ('result' in data) {
        const next = { request, result: data.result }
        setCurrent(next)
        setPrevious(next)
      } else {
        setCurrent({ request, error: data.error })
      }
    }
    function onError() {
      if (active) setCurrent({ request, error: 'The layout worker stopped unexpectedly.' })
    }
    instance.addEventListener('message', onMessage)
    instance.addEventListener('error', onError)
    const message: BoardLayoutMessage = { id, request }
    instance.postMessage(message)
    return () => {
      active = false
      instance.removeEventListener('message', onMessage)
      instance.removeEventListener('error', onError)
    }
  }, [request])
  return { current: current?.request === request ? current : undefined, previous }
}
