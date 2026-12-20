import type { LayoutMode } from '../api/investigationTypes'

export interface BoardPoint { x: number; y: number }
export interface BoardSize { width: number; height: number }
export type BoardFrame = BoardPoint & BoardSize

export interface BoardLayoutNode extends BoardSize {
  id: string
  group?: string
  fixed?: BoardPoint
}

export interface BoardLayoutEdge {
  id: string
  source: string
  target: string
}

export interface BoardLayoutRequest {
  mode: LayoutMode
  focal: string | null
  nodes: BoardLayoutNode[]
  edges: BoardLayoutEdge[]
}

export interface BoardLayoutResult {
  positions: Record<string, BoardPoint>
  frames: Record<string, BoardFrame>
}

export type BoardLayoutMessage = { id: number; request: BoardLayoutRequest }
export type BoardLayoutReply = { id: number } & ({ result: BoardLayoutResult } | { error: string })
