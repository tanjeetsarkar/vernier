import ELK, { type ElkNode, type LayoutOptions } from 'elkjs/lib/elk.bundled.js'

import type { BoardFrame, BoardLayoutEdge, BoardLayoutNode, BoardLayoutRequest, BoardLayoutResult, BoardPoint, BoardSize } from './boardLayoutTypes'

const elk = new ELK()
const gap = 36
const layered = {
  'elk.algorithm': 'org.eclipse.elk.layered',
  'elk.direction': 'RIGHT',
  'elk.edgeRouting': 'ORTHOGONAL',
  'elk.spacing.nodeNode': String(gap),
  'elk.layered.spacing.nodeNodeBetweenLayers': '72',
}

async function run(children: ElkNode[], edges: BoardLayoutEdge[], layoutOptions: LayoutOptions) {
  return elk.layout<ElkNode>({
    id: 'board-layout-root',
    children,
    edges: edges.map(({ id, source, target }) => ({ id, sources: [source], targets: [target] })),
    layoutOptions,
  })
}

function point({ x, y }: ElkNode): BoardPoint { return { x: x ?? 0, y: y ?? 0 } }

function containsEdge(ids: Set<string>, edge: BoardLayoutEdge) {
  return edge.source !== edge.target && ids.has(edge.source) && ids.has(edge.target)
}

function outwardForest(nodes: ElkNode[], edges: BoardLayoutEdge[], focal: string | null) {
  const neighbors = new Map(nodes.map(({ id }) => [id, new Set<string>()]))
  for (const { source, target } of edges) {
    neighbors.get(source)?.add(target)
    neighbors.get(target)?.add(source)
  }
  const roots = focal && neighbors.has(focal) ? [focal, ...neighbors.keys()] : [...neighbors.keys()]
  const visited = new Set<string>()
  const treeEdges: BoardLayoutEdge[] = []
  for (const root of roots) {
    if (visited.has(root)) continue
    visited.add(root)
    const queue = [root]
    for (let i = 0; i < queue.length; i++) {
      for (const child of neighbors.get(queue[i]) ?? []) {
        if (visited.has(child)) continue
        visited.add(child)
        queue.push(child)
        treeEdges.push({ id: `tree:${treeEdges.length}`, source: queue[i], target: child })
      }
    }
  }
  return treeEdges
}

function avoidFixed(boxes: (BoardSize & { id: string; suggested: BoardPoint })[], fixed: BoardFrame[]) {
  const positions = new Map<string, BoardPoint>()
  const placed = [...fixed]
  for (const { id, suggested, width, height } of boxes) {
    const box = { ...suggested, width, height }
    // ELK has no universal pin constraint; resolve collisions around fixed boxes without moving them.
    for (;;) {
      const intersection = placed.find((other) => (
        box.x < other.x + other.width + gap && box.x + width + gap > other.x
        && box.y < other.y + other.height + gap && box.y + height + gap > other.y
      ))
      if (!intersection) break
      box.y = intersection.y + intersection.height + gap
    }
    positions.set(id, { x: box.x, y: box.y })
    placed.push(box)
  }
  return positions
}

export async function layoutBoard({ mode, focal, nodes, edges }: BoardLayoutRequest): Promise<BoardLayoutResult> {
  if (!nodes.length) return { positions: {}, frames: {} }
  const ids = new Set(nodes.map(({ id }) => id))
  const graphEdges = edges.filter((edge) => containsEdge(ids, edge))
  const groups = new Map<string, BoardLayoutNode[]>()
  const owners = new Map<string, string>()
  const sizes = new Map<string, BoardSize>(nodes.map((node) => [node.id, node]))
  const children: ElkNode[] = []
  const inner = new Map<string, { group: string; offset: BoardPoint }>()
  for (const node of nodes) {
    if (mode === 'grouped' && node.group && !node.fixed) {
      groups.set(node.group, [...(groups.get(node.group) ?? []), node])
      owners.set(node.id, node.group)
    } else {
      children.push({
        id: node.id, width: node.width, height: node.height, ...node.fixed,
        ...(mode === 'stress' && node.fixed ? { layoutOptions: { 'elk.stress.fixed': 'true' } } : {}),
      })
    }
  }
  for (const [group, members] of groups) {
    const memberIds = new Set(members.map(({ id }) => id))
    const box = await run(members, graphEdges.filter((edge) => containsEdge(memberIds, edge)), {
      ...layered, 'elk.padding': '[top=64,left=24,bottom=24,right=24]',
    })
    for (const member of box.children ?? []) inner.set(member.id, { group, offset: point(member) })
    const size = { width: box.width ?? 0, height: box.height ?? 0 }
    sizes.set(group, size)
    children.push({ id: group, ...size })
  }
  const topEdges = graphEdges.map((edge) => ({
    ...edge, source: owners.get(edge.source) ?? edge.source, target: owners.get(edge.target) ?? edge.target,
  })).filter(({ source, target }) => source !== target)

  const layout = await (mode === 'radial'
    ? run(children, outwardForest(children, topEdges, focal), {
      'elk.algorithm': 'org.eclipse.elk.radial',
      'elk.radial.centerOnRoot': 'true',
      'elk.spacing.nodeNode': String(gap * 2),
    })
    : run(children, topEdges, mode === 'grouped' ? {
      'elk.algorithm': 'org.eclipse.elk.disco',
      'elk.disco.componentCompaction.componentLayoutAlgorithm': 'org.eclipse.elk.layered',
      'elk.spacing.componentComponent': String(gap * 2),
    } : mode === 'stress' ? {
      'elk.algorithm': 'org.eclipse.elk.stress', 'elk.stress.desiredEdgeLength': '330',
    } : layered))

  const fixed = new Map(nodes.flatMap((node) => node.fixed ? [[node.id, { ...node.fixed, width: node.width, height: node.height }]] : []))
  const movable = (layout.children ?? []).flatMap((node) => {
    const size = sizes.get(node.id)
    return size && !fixed.has(node.id) ? [{ id: node.id, width: size.width, height: size.height, suggested: point(node) }] : []
  })
  const top = avoidFixed(movable, [...fixed.values()])
  const positions = new Map<string, BoardPoint>()
  const frames = new Map<string, BoardFrame>()
  for (const node of nodes) {
    const nested = inner.get(node.id)
    const saved = node.fixed ?? top.get(node.id)
    if (saved) positions.set(node.id, saved)
    else if (nested) {
      const frame = top.get(nested.group)
      if (frame) positions.set(node.id, { x: frame.x + nested.offset.x, y: frame.y + nested.offset.y })
    }
  }
  for (const group of groups.keys()) {
    const position = top.get(group)
    const size = sizes.get(group)
    if (position && size) frames.set(group, { ...position, ...size })
  }
  return { positions: Object.fromEntries(positions), frames: Object.fromEntries(frames) }
}
