import { Background, Controls, ReactFlow, type Edge, type Node } from '@xyflow/react'
import '@xyflow/react/dist/style.css'

export function GraphView({ nodes, edges }: { nodes: Node[]; edges: Edge[] }) {
  return (
    <div className="h-80 w-full rounded border border-slate-200" data-testid="graph">
      <ReactFlow nodes={nodes} edges={edges} fitView nodesConnectable={false}>
        <Background />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  )
}
