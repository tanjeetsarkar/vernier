import { layoutBoard } from './boardLayout'
import type { BoardLayoutMessage, BoardLayoutReply } from './boardLayoutTypes'

globalThis.addEventListener('message', (event: MessageEvent<BoardLayoutMessage>) => {
  const { id, request } = event.data
  const reply = (message: BoardLayoutReply) => globalThis.postMessage(message)
  void layoutBoard(request).then(
    (result) => reply({ id, result }),
    (error: unknown) => reply({ id, error: error instanceof Error ? error.message : String(error) }),
  )
})
