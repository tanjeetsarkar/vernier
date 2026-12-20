import { Background, Controls, ReactFlow, type Edge, type Node } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { useMemo, useState } from 'react'

import { graphFromFlow, hubNode } from '../../lib/egoGraph'
import { useIsMobile } from '../../lib/useMediaQuery'
import { EgoExplorerView } from './EgoExplorerView'

/**
 * Below 768px a node-link canvas is unreadable, so the graph opens as an ego explorer centred on
 * its best-connected node; "Open full canvas" (or "Ego view" on desktop) switches layouts.
 */
export function GraphView({ nodes, edges }: { nodes: Node[]; edges: Edge[] }) {
  const mobile = useIsMobile()
  const [override, setOverride] = useState<'ego' | 'canvas' | null>(null)
  const mode = override ?? (mobile ? 'ego' : 'canvas')
  const graph = useMemo(() => graphFromFlow(nodes, edges), [nodes, edges])
  const focal = useMemo(() => hubNode(graph), [graph])

  return (
    <div className="min-w-0">
      {focal && (
        <div className="mb-1.5 flex justify-end">
          <button
            type="button"
            data-testid="graph-mode-toggle"
            className="min-h-9 rounded border border-slate-300 px-2.5 text-[11px] text-slate-700"
            onClick={() => setOverride(mode === 'ego' ? 'canvas' : 'ego')}
          >
            {mode === 'ego' ? 'Open full canvas' : 'Ego view'}
          </button>
        </div>
      )}
      {mode === 'ego' && focal ? (
        <EgoExplorerView graph={graph} focal={focal} />
      ) : (
        <div className="h-80 w-full rounded border border-slate-200" data-testid="graph">
          <ReactFlow nodes={nodes} edges={edges} fitView nodesConnectable={false}>
            <Background />
            <Controls showInteractive={false} />
          </ReactFlow>
        </div>
      )}
    </div>
  )
}
