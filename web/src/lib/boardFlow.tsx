import {
  BaseEdge, EdgeLabelRenderer, getBezierPath, getSmoothStepPath, useViewportStore,
  type Edge, type EdgeProps, type Node, type NodeProps,
} from '@xyflow/react'
import type { LayoutMode } from '../api/investigationTypes'
import { BoardHandles } from '../components/investigation/EntityNodeCard'
import { statusStyle, type BoardThread } from './boardGraph'

export type ComboFlowNode = Node<{
  label: string
  count: number
  open: boolean
  toggle: () => void
}, 'combo'>

export function ComboNode({ data }: NodeProps<ComboFlowNode>) {
  return (
    <div className="rounded-lg border-2 border-dashed border-indigo-400 bg-indigo-50 p-2 text-sm text-indigo-950" data-testid="board-combo-node" onDoubleClick={data.toggle}>
      <BoardHandles />
      <button type="button" aria-expanded={data.open} data-testid="board-combo-toggle" className="nodrag nopan flex w-full items-center gap-2 text-left" onDoubleClick={(event) => event.stopPropagation()} onClick={(event) => { if (event.detail < 2) data.toggle() }}>
        <span aria-hidden="true">{data.open ? '▾' : '▸'}</span>
        <span className="min-w-0 flex-1">{data.label}</span>
        <span className="rounded-full bg-white px-2 font-semibold">{data.count}</span>
      </button>
    </div>
  )
}

export type GroupFlowNode = Node<{ label: string; open: boolean; toggle: () => void }, 'frame'>

export function GroupNode({ data }: NodeProps<GroupFlowNode>) {
  return (
    <div className="h-full rounded-xl border-2 border-indigo-300 bg-indigo-50/45 p-2" data-testid="board-group-frame">
      <button type="button" aria-expanded={data.open} data-testid="board-group-toggle" className="nodrag nopan max-w-full truncate rounded bg-indigo-100 px-2 py-1 text-left text-xs font-semibold text-indigo-950" onClick={data.toggle} title={data.label}>
        {data.open ? '▾' : '▸'} {data.label}
      </button>
    </div>
  )
}

export type ThreadEdge = Edge<BoardThread & {
  mode: LayoutMode
  related: boolean
  dimmed: boolean
  hovered: boolean
}, 'thread'>

export function InvestigationThread(props: EdgeProps<ThreadEdge>) {
  const compact = useViewportStore((state) => state.transform[2] < 0.45)
  const full = useViewportStore((state) => state.transform[2] > 0.85)
  const { id, source, target, data, selected, sourceX, sourceY, targetX, targetY } = props
  if (!data) return null
  const loopHeight = sourceY - 55
  const path = source === target
    ? [`M ${sourceX} ${sourceY} C ${sourceX + 45} ${loopHeight}, ${targetX - 45} ${loopHeight}, ${targetX} ${targetY}`, (sourceX + targetX) / 2, loopHeight + 13] as const
    : data.mode === 'layered' || data.mode === 'grouped' ? getSmoothStepPath({ ...props, borderRadius: 0 }) : getBezierPath(props)
  const [d, x, y] = path
  const { stroke, dash, label } = statusStyle[data.status]
  const opacity = data.dimmed && !selected && !data.hovered ? 0.23 : 1
  const showLabel = !compact && (data.hovered || selected || data.related || full && !data.dimmed)
  return (
    <>
      <BaseEdge
        id={id} path={d} data-testid="board-thread" data-epistemic-status={data.status} data-dimmed={data.dimmed}
        style={{ stroke, strokeDasharray: dash, strokeWidth: Math.min(7, 1.5 + Math.log2(data.statements.length + 1)), opacity }}
      />
      {showLabel && (
        <EdgeLabelRenderer>
          <span
            aria-hidden="true"
            data-testid={data.status === 'contradiction' ? 'board-thread-conflict' : undefined}
            className={`absolute rounded bg-white px-1 text-[11px] shadow-sm ${data.status === 'contradiction' ? 'font-semibold text-red-800' : 'text-slate-700'}`}
            style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)`, opacity }}
          >
            {data.status === 'contradiction' ? `${label}: ` : ''}{data.label}
          </span>
        </EdgeLabelRenderer>
      )}
    </>
  )
}

