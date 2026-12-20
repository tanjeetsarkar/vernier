import {
  Background, Controls, ReactFlow, ReactFlowProvider, useReactFlow, type NodeChangeset,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { useContext, useEffect, useMemo, useRef, useState } from 'react'

import type { CanvasPosition, CanvasView, LayoutMode } from '../../api/investigationTypes'
import {
  boardCombos, boardDateBins, boardFocal, boardGroup, boardScope, boardThreads,
  filterBoardDates, hiddenNeighbors, HUB_LIMIT, indexBoard, statusStyle, type BoardDateRange, type GroupMode,
} from '../../lib/boardGraph'
import { ComboNode, GroupNode, InvestigationThread, type ComboFlowNode, type GroupFlowNode, type ThreadEdge } from '../../lib/boardFlow'
import { useBoardLayout } from '../../lib/boardLayoutClient'
import type { BoardLayoutRequest, BoardPoint } from '../../lib/boardLayoutTypes'
import { BoardTimeBar } from '../../lib/boardTimeBar'
import { SheetContext, useSheet } from '../../lib/sheet'
import { SheetProvider } from '../BottomSheet'
import { EntityNodeCard, type EntityFlowNode } from './EntityNodeCard'
import { SelectiveExpandSheet } from './SelectiveExpandSheet'

interface Props {
  board: CanvasView
  projectId: string
  selectedId: string | null
  mobile: boolean
  onInspect: (entityId: string) => void
  onSave: (nodes: CanvasPosition[]) => Promise<void>
  onClip: (entityId: string, file: File) => void
}

type FlowNode = EntityFlowNode | ComboFlowNode | GroupFlowNode
const nodeTypes = { entity: EntityNodeCard, combo: ComboNode, frame: GroupNode }
const edgeTypes = { thread: InvestigationThread }
const modes: Record<LayoutMode, string> = { layered: 'Layered', radial: 'Radial', grouped: 'Grouped', stress: 'Stress' }
const groups: Record<GroupMode, string> = { source: 'Source', hypothesis: 'Hypothesis', jurisdiction: 'Jurisdiction' }

function toggleKey(prior: Set<string>, id: string) {
  const next = new Set(prior)
  if (!next.delete(id)) next.add(id)
  return next
}

export function InvestigationCanvas(props: Props) {
  const outerSheet = useContext(SheetContext)
  const canvas = <ReactFlowProvider key={props.projectId}><Canvas {...props} /></ReactFlowProvider>
  return outerSheet ? canvas : <SheetProvider>{canvas}</SheetProvider>
}

function Canvas({ board, projectId, selectedId, mobile, onInspect, onSave, onClip }: Props) {
  const sheet = useSheet()
  const flow = useReactFlow<FlowNode, ThreadEdge>()
  const index = useMemo(() => indexBoard(board), [board])
  const [initialFocal] = useState(() => boardFocal(index, selectedId))
  const focal = boardFocal(index, initialFocal)
  const [mode, setMode] = useState<LayoutMode>(() => {
    const kind = selectedId ? index.entities.get(selectedId)?.schema_type : undefined
    return kind === 'Person' || kind === 'Facility' || kind === 'Organization' ? 'radial' : 'layered'
  })
  const [keepSaved, setKeepSaved] = useState(true)
  const [groupMode, setGroupMode] = useState<GroupMode>('source')
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [openCombos, setOpenCombos] = useState<Set<string>>(new Set())
  const [closedGroups, setClosedGroups] = useState<Set<string>>(new Set())
  const [range, setRange] = useState<BoardDateRange | null>(null)
  const [selection, setSelection] = useState<{ id: string | null; from: string | null }>()
  const active = selection?.from === selectedId ? selection.id : selectedId
  const [hover, setHover] = useState<string | null>(null)
  const [activeEdge, setActiveEdge] = useState<string | null>(null)
  const [pins, setPins] = useState(new Map<string, BoardPoint>())
  const [drag, setDrag] = useState(new Map<string, BoardPoint>())
  const drags = useRef(new Set<string>())
  const saving = useRef(new Set<string>())
  const [savingIds, setSavingIds] = useState(new Set<string>())
  const [saveError, setSaveError] = useState<string>()
  const fitted = useRef(false)

  const scoped = useMemo(() => boardScope(index, focal, expanded, new Set(pins.keys())), [index, focal, expanded, pins])
  const bins = useMemo(() => boardDateBins(index), [index])
  const dates = mode === 'stress' ? range : null
  const visible = useMemo(() => filterBoardDates(index, scoped, dates), [index, scoped, dates])
  const fixed = useMemo(() => {
    const values = new Map(pins)
    for (const [id, node] of index.nodes) {
      if (!values.has(id) && (node.pinned || keepSaved && (node.x !== 0 || node.y !== 0))) values.set(id, { x: node.x, y: node.y })
    }
    return values
  }, [index, pins, keepSaved])
  const combos = useMemo(() => boardCombos(index, visible.ids, new Set(fixed.keys())), [index, visible, fixed])
  const threads = useMemo(() => boardThreads(visible.links, visible.ids, combos, openCombos), [visible, combos, openCombos])

  const projection = useMemo(() => {
    const grouped = new Map<string, { id: string; label: string }>()
    const hidden = new Set(combos.filter(({ id }) => !openCombos.has(id)).flatMap(({ members }) => members))
    const request: BoardLayoutRequest = { mode, focal, nodes: [], edges: [...threads] }
    for (const id of visible.ids) {
      const node = index.nodes.get(id)
      const entity = index.entities.get(id)
      if (!node || !entity || hidden.has(id)) continue
      const saved = fixed.get(id)
      const group = mode === 'grouped' && !saved ? boardGroup(index, entity, node, groupMode) : undefined
      if (group) grouped.set(id, group)
      const blocked = node.ui_state === 'blocked' || node.ui_state === 'paywall'
      request.nodes.push({ id, width: 250, height: blocked ? 260 : 160, fixed: saved, group: group?.id })
    }
    for (const { id, parent } of combos) {
      const group = grouped.get(parent)
      if (group) grouped.set(id, group)
      request.nodes.push({ id, width: 220, height: 42, group: group?.id })
      if (openCombos.has(id)) request.edges.push({ id: `${id}:control`, source: parent, target: id })
    }
    return { request, grouped }
  }, [index, visible, fixed, combos, openCombos, mode, focal, threads, groupMode])

  const { request, grouped } = projection
  const { current, previous } = useBoardLayout(request)
  const result = current?.result ?? previous?.result
  const ready = request.nodes.length > 0 && Boolean(current)
  useEffect(() => {
    if (!ready || fitted.current || !flow.viewportInitialized) return
    fitted.current = true
    void flow.fitView({ padding: 0.15, maxZoom: 1 })
  }, [flow, ready])

  function expose(ids: string[]) {
    setExpanded((prior) => new Set([...prior, ...ids]))
  }
  function expand(entityId: string) {
    const neighbors = hiddenNeighbors(index, scoped, entityId)
    const ids = [...new Set(neighbors.map(({ id }) => id))]
    if (ids.length <= HUB_LIMIT) expose(ids)
    else sheet.open('Selective Expand', <SelectiveExpandSheet neighbors={neighbors} onConfirm={(chosen) => { expose(chosen); sheet.close() }} />)
  }
  function inspect(id: string) {
    setSelection({ id, from: selectedId })
    onInspect(id)
  }
  function absolute(position: BoardPoint, parentId?: string) {
    const frame = parentId ? result?.frames[parentId] : undefined
    return frame ? { x: position.x + frame.x, y: position.y + frame.y } : position
  }
  async function persist(id: string, position: BoardPoint) {
    if (saving.current.has(id)) return
    saving.current.add(id)
    const prior = pins.get(id)
    setSaveError(undefined)
    setSavingIds(new Set(saving.current))
    setPins((values) => new Map(values).set(id, position))
    setDrag((positions) => { const next = new Map(positions); next.delete(id); return next })
    try {
      await onSave([{ entity_id: id, ...position, pinned: true }])
    } catch (error) {
      setPins((values) => {
        const next = new Map(values)
        if (prior) next.set(id, prior)
        else next.delete(id)
        return next
      })
      setSaveError(`Could not save the card position.${error instanceof Error ? ` ${error.message}` : ''}`)
    } finally {
      saving.current.delete(id)
      setSavingIds(new Set(saving.current))
    }
  }
  function onNodesChange(changes: NodeChangeset<FlowNode>) {
    for (const change of changes) {
      if (change.type === 'select' && change.selected && index.entities.has(change.id)) setSelection({ id: change.id, from: selectedId })
      if (change.type !== 'position' || !change.position || !index.entities.has(change.id)) continue
      const node = flow.getNode(change.id)
      const position = absolute(change.position, node?.parentId)
      if (change.dragging) {
        drags.current.add(change.id)
        setDrag((prior) => new Map(prior).set(change.id, position))
      } else if (!drags.current.has(change.id)) {
        void persist(change.id, position)
      }
    }
  }

  const comboById = new Map(combos.map((combo) => [combo.id, combo]))
  const contested = new Set(board.contested_entity_ids)
  const confidence = new Map<string, number>()
  for (const link of visible.links) {
    for (const id of [link.source_entity_id, link.target_entity_id]) confidence.set(id, Math.max(confidence.get(id) ?? 0, link.confidence))
  }
  const frames = new Map([...grouped.values()].map((group) => [group.id, group.label]))
  const flowNodes: FlowNode[] = []
  for (const [id, label] of frames) {
    const frame = result?.frames[id]
    if (!frame) continue
    const open = !closedGroups.has(id)
    flowNodes.push({
      id, type: 'frame', position: { x: frame.x, y: frame.y }, width: frame.width, height: open ? frame.height : 48,
      zIndex: -1, draggable: false, selectable: false, focusable: false, data: { label, open, toggle: () => setClosedGroups((prior) => toggleKey(prior, id)) },
    })
  }
  for (const [i, layoutNode] of request.nodes.entries()) {
    const { id, group, width } = layoutNode
    const frame = group ? result?.frames[group] : undefined
    const previousPoint = result?.positions[id]
    const point = drag.get(id) ?? fixed.get(id) ?? previousPoint ?? { x: (i % 3) * 296 + 12, y: Math.floor(i / 3) * 296 + 12 }
    const position = frame ? { x: point.x - frame.x, y: point.y - frame.y } : point
    const placement = { id, position, width, parentId: frame ? group : undefined, hidden: !!group && closedGroups.has(group) }
    const combo = comboById.get(id)
    if (combo) {
      flowNodes.push({
        ...placement, type: 'combo', draggable: false, selectable: false, focusable: false,
        data: { count: combo.members.length, label: `${combo.kind} cluster`, open: openCombos.has(id), toggle: () => setOpenCombos((prior) => toggleKey(prior, id)) },
      })
      continue
    }
    const node = index.nodes.get(id)!
    const entity = index.entities.get(id)!
    const more = [...(index.adjacency.get(id)?.keys() ?? [])].filter((key) => !scoped.has(key)).length
    flowNodes.push({
      ...placement, type: 'entity', selected: active === id,
      draggable: (ready || drag.has(id)) && !savingIds.has(id), ariaLabel: entity.primary_name,
      data: {
        projectId, entity, node, point, mobile, pinned: pins.has(id) || node.pinned, contested: contested.has(id), confidence: confidence.get(id),
        more, onExpand: () => expand(id), onInspect: () => inspect(id), onClip: (file) => onClip(id, file),
      },
    })
  }
  const endpoints = new Set(flowNodes.filter((node) => !node.hidden).map(({ id }) => id))
  const flowEdges: ThreadEdge[] = threads.filter(({ source, target }) => endpoints.has(source) && endpoints.has(target)).map((thread) => {
    const related = active === thread.source || active === thread.target
    return {
      id: thread.id, source: thread.source, target: thread.target, type: 'thread', selected: activeEdge === thread.id,
      ariaLabel: `${statusStyle[thread.status].label}: ${thread.label}`,
      data: { ...thread, mode, related, dimmed: active != null && !related, hovered: hover === thread.id },
    }
  })

  return (
    <section aria-label="Investigation canvas" className="min-w-0 space-y-2" data-testid="investigation-canvas">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
        <label>Layout{' '}
          <select aria-label="Canvas layout" value={mode} onChange={(event) => { setKeepSaved(false); setMode(event.target.value as LayoutMode) }} className="rounded border border-slate-300 p-1.5" data-testid="board-layout">
            {Object.entries(modes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        {mode === 'grouped' && <label>Group by{' '}
          <select value={groupMode} onChange={(event) => setGroupMode(event.target.value as GroupMode)} data-testid="board-group-by" className="rounded border border-slate-300 p-1.5">
            {Object.entries(groups).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>}
        <p aria-live="polite" className="text-xs text-slate-600">{savingIds.size > 0 ? 'Saving position…' : !ready && request.nodes.length ? 'Arranging evidence…' : ''}</p>
      </div>
      {saveError && <p role="alert" data-testid="board-save-error" className="text-sm text-red-800">{saveError}</p>}
      {current?.error && <p role="status" data-testid="board-layout-error" className="text-xs text-amber-900">Layout unavailable. {current.error}</p>}
      {mode === 'stress' && <BoardTimeBar bins={bins} range={range} onChange={setRange} />}
      <div className="h-[min(64vh,40rem)] min-h-72 w-full min-w-0 overflow-hidden rounded border border-slate-200" data-testid="board-flow" data-layout={mode} aria-busy={request.nodes.length > 0 && !ready}>
        {flowNodes.length ? (
          <ReactFlow<FlowNode, ThreadEdge>
            nodes={flowNodes} edges={flowEdges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
            minZoom={0.12} maxZoom={2} nodeDragThreshold={mobile ? 8 : 2}
            nodesConnectable={false} deleteKeyCode={null} multiSelectionKeyCode={null}
            selectionKeyCode={null} zoomOnDoubleClick={false} zoomOnScroll={!mobile}
            edgesReconnectable={false} selectNodesOnDrag={false} preventScrolling={!mobile}
            onNodesChange={onNodesChange}
            onNodeDragStop={(_event, node) => {
              if (node.type !== 'entity' || !drags.current.delete(node.id)) return
              void persist(node.id, absolute(node.position, node.parentId))
            }}
            onNodeClick={(_event, node) => { if (node.type === 'entity') setSelection({ id: node.id, from: selectedId }) }}
            onEdgeMouseEnter={(_event, edge) => setHover(edge.id)}
            onEdgeMouseLeave={() => setHover(null)}
            onEdgeClick={(_event, edge) => setActiveEdge(edge.id)}
            onEdgesChange={(changes) => {
              for (const change of changes) if (change.type === 'select') setActiveEdge((prior) => change.selected ? change.id : prior === change.id ? null : prior)
            }}
            onPaneClick={() => { setSelection({ id: null, from: selectedId }); setActiveEdge(null) }}
          >
            <Background />
            <Controls showInteractive={false} />
          </ReactFlow>
        ) : <p className="p-4 text-sm text-slate-600">{board.nodes.length ? 'No cards match the current view.' : 'No evidence cards on this board yet.'}</p>}
      </div>
    </section>
  )
}
