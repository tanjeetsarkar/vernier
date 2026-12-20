/** @vitest-environment jsdom */
import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { CanvasView, EntityLink, LayoutMode } from '../api/investigationTypes'
import { boardCombos, boardDateBins, boardScope, boardThreads, filterBoardDates, hiddenNeighbors, indexBoard } from './boardGraph'
import { layoutBoard } from './boardLayout'
import { useBoardLayout } from './boardLayoutClient'
import type { BoardLayoutMessage, BoardLayoutReply, BoardLayoutRequest } from './boardLayoutTypes'

function star(leaves: number): CanvasView {
  const ids = ['hub', ...Array.from({ length: leaves }, (_, i) => `leaf-${i}`)]
  const timestamp = '2026-01-01T00:00:00Z'
  const links: EntityLink[] = ids.slice(1).map((id, i) => ({
    id: `link-${i}`, source_entity_id: 'hub', target_entity_id: id, relation: 'cites',
    epistemic_status: i === 0 ? 'contradiction' : 'verified', statement_ids: ['shared', id],
    confidence: 80, start_date: null, end_date: null,
  }))
  return {
    nodes: ids.map((id) => ({
      project_id: 'case', entity_id: id, node_kind: id === 'hub' ? 'Person' : 'Document',
      x: 0, y: 0, pinned: false, collapsed: false, group_id: null, ui_state: 'normal', ui_meta: {},
    })),
    entities: ids.map((id) => ({
      id, schema_type: id === 'hub' ? 'Person' : 'Document', primary_name: id,
      country: null, source_document_id: null,
      created_at: timestamp, updated_at: timestamp, thumbnail_blob_hash: null,
    })),
    links, judgements: [], contested_entity_ids: [], resolution_groups: {},
  }
}

describe('investigation board graph', () => {
  it('starts with one hop but does not silently expose a high-degree hub', () => {
    const normal = indexBoard(star(15))
    expect(boardScope(normal, 'hub', new Set(), new Set()).size).toBe(16)
    const board = star(16)
    board.nodes[1].pinned = true
    board.links.push({ ...board.links[2], id: 'additional-thread', relation: 'contradicts' })
    const hub = indexBoard(board)
    const initial = boardScope(hub, 'hub', new Set(), new Set())
    expect([...initial]).toEqual(['hub', 'leaf-0'])
    expect(new Set(hiddenNeighbors(hub, initial, 'hub').map(({ id }) => id)).size).toBe(15)
    expect(boardScope(hub, 'hub', new Set(['leaf-2']), new Set())).toEqual(new Set(['hub', 'leaf-0', 'leaf-2']))
  })

  it('merges seven matching leaves into one thread without losing conflict or double-counting a statement', () => {
    const board = indexBoard(star(7))
    const ids = boardScope(board, 'hub', new Set(), new Set())
    const combos = boardCombos(board, ids, new Set())
    expect(combos[0]?.members).toHaveLength(7)
    expect(boardCombos(board, ids, new Set(['leaf-0']))).toHaveLength(0)
    const collapsed = boardThreads(board.links, ids, combos, new Set())
    expect(collapsed).toHaveLength(1)
    expect(collapsed[0]).toMatchObject({ source: 'hub', target: combos[0].id, status: 'contradiction' })
    expect(collapsed[0].statements).toHaveLength(8)
    expect(boardThreads(board.links, ids, combos, new Set([combos[0].id]))).toHaveLength(7)
  })

  it('keeps overlapping date intervals, removes old evidence, and retains undated links', () => {
    const board = star(4)
    board.links[0].start_date = '2026-01-01'
    board.links[0].end_date = '2026-01-25'
    board.links[1].end_date = '2026-01-12'
    board.evidence_dates = { 'leaf-2': '2026-01-03T01:00:00Z' }
    const index = indexBoard(board)
    expect(boardDateBins(index).map(([date]) => date)).toEqual(['2026-01-01', '2026-01-03', '2026-01-12', '2026-01-25'])
    const visible = filterBoardDates(index, new Set(index.entities.keys()), { start: '2026-01-15', end: '2026-01-20' })
    expect([...visible.ids]).toEqual(['hub', 'leaf-0', 'leaf-3'])
    expect(visible.links.map(({ id }) => id)).toEqual(['link-0', 'link-3'])
    expect(filterBoardDates(index, new Set(index.entities.keys()), null).links).toHaveLength(4)
  })
})

describe('worker layout algorithms', () => {
  const fixture: Omit<BoardLayoutRequest, 'mode'> = {
    focal: 'hub',
    nodes: [
      { id: 'hub', width: 250, height: 160, group: 'records', fixed: { x: -43, y: 0 } },
      { id: 'a', width: 250, height: 160, group: 'records' },
      { id: 'b', width: 250, height: 160, group: 'records' },
      { id: 'c', width: 250, height: 260 },
      { id: 'orphan', width: 250, height: 160, fixed: { x: 0, y: -90 } },
    ],
    edges: [
      { id: 'in', source: 'a', target: 'hub' }, { id: 'out', source: 'hub', target: 'b' },
      { id: 'cycle', source: 'b', target: 'a' }, { id: 'self', source: 'a', target: 'a' },
    ],
  }

  it('preserves exact saved points in every mode, handles cycles, and builds bounded group frames', async () => {
    const modes: LayoutMode[] = ['layered', 'radial', 'grouped', 'stress']
    const layouts = []
    for (const mode of modes) {
      const result = await layoutBoard({ ...fixture, mode })
      expect(result.positions.hub).toEqual({ x: -43, y: 0 })
      expect(result.positions.orphan).toEqual({ x: 0, y: -90 })
      expect(Object.keys(result.positions)).toHaveLength(5)
      expect(Object.values(result.positions).every((p) => Number.isFinite(p.x) && Number.isFinite(p.y))).toBe(true)
      layouts.push(result)
    }
    expect(new Set(layouts.map(({ positions }) => JSON.stringify(positions.a))).size).toBeGreaterThanOrEqual(3)
    const grouped = layouts[2]
    const frame = grouped.frames.records
    expect(frame).toBeDefined()
    for (const { x, y } of [grouped.positions.a, grouped.positions.b]) {
      expect(x).toBeGreaterThan(frame.x)
      expect(x + 250).toBeLessThanOrEqual(frame.x + frame.width)
      expect(y + 160).toBeLessThanOrEqual(frame.y + frame.height)
    }
  })

  it('ignores late replies after switching layout or unmounting', () => {
    class FakeWorker extends EventTarget {
      static active: FakeWorker
      requests: BoardLayoutMessage[] = []
      terminate = vi.fn()
      constructor() {
        super()
        FakeWorker.active = this
      }
      postMessage(message: BoardLayoutMessage) { this.requests.push(message) }
      reply(data: BoardLayoutReply) { this.dispatchEvent(new MessageEvent('message', { data })) }
    }
    vi.stubGlobal('Worker', FakeWorker)
    try {
      const options: { initialProps: BoardLayoutRequest } = { initialProps: { ...fixture, mode: 'layered' } }
      const hook = renderHook(useBoardLayout, options)
      const worker = FakeWorker.active
      hook.rerender({ ...fixture, mode: 'radial' })
      const [stale, fresh] = worker.requests
      act(() => worker.reply({ id: stale.id, result: { positions: { a: { x: 0, y: 0 } }, frames: {} } }))
      expect(hook.result.current.previous).toBeUndefined()
      act(() => worker.reply({ id: fresh.id, result: { positions: { a: { x: 100, y: 100 } }, frames: {} } }))
      expect(hook.result.current.current?.result?.positions.a).toEqual({ x: 100, y: 100 })
      act(() => worker.reply({ id: stale.id, error: 'stale error' }))
      expect(hook.result.current.current?.error).toBeUndefined()
      hook.unmount()
      expect(worker.terminate).toHaveBeenCalledOnce()
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
