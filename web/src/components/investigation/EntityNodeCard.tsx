import { Handle, Position, useViewportStore, type Node as FlowNode, type NodeProps } from '@xyflow/react'
import { useEffect, useId, useRef, useState, type ClipboardEvent, type PointerEvent } from 'react'

import { api } from '../../api/client'
import type { BoardEntity, CanvasNode, EntityKind } from '../../api/investigationTypes'
import type { BoardPoint } from '../../lib/boardLayoutTypes'

const kindStyle: Record<EntityKind, { glyph: string; tint: string }> = {
  Person: { glyph: '●', tint: 'border-indigo-300 bg-indigo-50' },
  Organization: { glyph: '▦', tint: 'border-blue-300 bg-blue-50' },
  Facility: { glyph: '⌂', tint: 'border-sky-300 bg-sky-50' },
  Asset: { glyph: '◆', tint: 'border-emerald-300 bg-emerald-50' },
  Domain: { glyph: '◎', tint: 'border-violet-300 bg-violet-50' },
  Media: { glyph: '▧', tint: 'border-pink-300 bg-pink-50' },
  Event: { glyph: '◷', tint: 'border-orange-300 bg-orange-50' },
  Document: { glyph: '▤', tint: 'border-cyan-300 bg-cyan-50' },
  Claim: { glyph: '✦', tint: 'border-teal-300 bg-teal-50' },
}

const primarySources = new Map([
  ['SEC EDGAR', 'https://www.sec.gov/edgar/search/'],
  ['CourtListener', 'https://www.courtlistener.com/'],
  ['OpenAlex', 'https://openalex.org/'],
])

export interface EntityCardData extends Record<string, unknown> {
  projectId: string
  entity: BoardEntity
  node: CanvasNode
  point: BoardPoint
  mobile: boolean
  pinned: boolean
  contested: boolean
  confidence?: number
  more: number
  onExpand: () => void
  onInspect: () => void
  onClip: (file: File) => void
}

export type EntityFlowNode = FlowNode<EntityCardData, 'entity'>

export function BoardHandles() {
  return (
    <>
      <Handle type="target" position={Position.Left} isConnectable={false} className="pointer-events-none opacity-0" />
      <Handle type="source" position={Position.Right} isConnectable={false} className="pointer-events-none opacity-0" />
    </>
  )
}

function ProjectPreview({ projectId, id }: { projectId: string; id: string }) {
  const [url, setUrl] = useState<string>()
  useEffect(() => {
    const controller = new AbortController()
    let objectUrl: string | undefined
    void api.nodeThumbnail(projectId, id, controller.signal).then((blob) => {
      if (controller.signal.aborted || blob.type !== 'image/png') return
      objectUrl = URL.createObjectURL(blob)
      setUrl(objectUrl)
    }).catch(() => { /* An unpreviewable document still has its normal evidence card. */ })
    return () => {
      controller.abort()
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [id, projectId])
  return url && <img src={url} alt="Project evidence preview" draggable={false} className="max-h-24 w-full rounded object-cover" data-testid="board-node-preview" />
}

function ClipDropZone({ onClip }: { onClip: (file: File) => void }) {
  const id = useId()
  const [dragging, setDragging] = useState(false)
  const [showPaste, setShowPaste] = useState(false)
  const [markup, setMarkup] = useState('')
  function sendMarkup(text: string) {
    const value = text.trim()
    if (value) onClip(new File([value], 'pasted-clip.html', { type: 'text/html' }))
  }
  function onPaste(event: ClipboardEvent) {
    if (event.target instanceof HTMLTextAreaElement) return
    const file = event.clipboardData.files[0]
    const html = event.clipboardData.getData('text/html')
    if (file || html) {
      event.preventDefault()
      if (file) onClip(file)
      else sendMarkup(html)
    }
  }
  return (
    <div
      role="group"
      aria-label="Manual clip drop zone"
      tabIndex={0}
      className={`nodrag nopan mt-2 rounded border border-dashed border-amber-600 p-2 text-[11px] ${dragging ? 'bg-amber-200' : 'bg-amber-100'}`}
      data-testid="board-clip-drop"
      onClick={(event) => event.stopPropagation()}
      onDragOver={(event) => { event.preventDefault(); event.stopPropagation(); setDragging(true) }}
      onDragLeave={(event) => { if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragging(false) }}
      onDrop={(event) => {
        event.preventDefault()
        event.stopPropagation()
        setDragging(false)
        const file = event.dataTransfer.files[0]
        if (file) onClip(file)
      }}
      onPaste={onPaste}
    >
      <p className="font-medium">Drop a PDF or screenshot</p>
      <div className="mt-0.5 flex flex-wrap items-center gap-2">
        <label htmlFor={id} className="cursor-pointer underline">Choose file</label>
        <input id={id} type="file" className="sr-only" accept="application/pdf,image/png,image/jpeg,image/webp" onChange={(event) => {
          const file = event.currentTarget.files?.[0]
          event.currentTarget.value = ''
          if (file) onClip(file)
        }} />
        <button type="button" className="underline" aria-expanded={showPaste} onClick={() => setShowPaste(!showPaste)}>Paste HTML</button>
      </div>
      {showPaste && (
        <div className="mt-1">
          <textarea aria-label="Pasted HTML" rows={2} value={markup} onChange={(event) => setMarkup(event.target.value)} className="nowheel w-full rounded border border-amber-600 bg-white p-1" />
          <button type="button" disabled={!markup.trim()} onClick={() => { sendMarkup(markup); setMarkup(''); setShowPaste(false) }} className="underline disabled:no-underline">Attach HTML</button>
        </div>
      )}
    </div>
  )
}

export function EntityNodeCard({ data, selected }: NodeProps<EntityFlowNode>) {
  const compact = useViewportStore((state) => state.transform[2] < 0.45)
  const full = useViewportStore((state) => state.transform[2] > 0.85)
  const { entity, node, point, projectId, mobile, pinned, contested, confidence, more, onInspect, onExpand, onClip } = data
  const blocked = node.ui_state === 'blocked' || node.ui_state === 'paywall'
  const kind = kindStyle[entity.schema_type]
  const metadata = node.ui_meta
  const preview = !blocked && !compact && (
    (entity.schema_type === 'Media' && entity.source_document_id)
    || (metadata.clip_sha256 && metadata.resolved_document_id)
  )
  const title = entity.primary_name
  const subtitle = metadata.url ?? entity.identifiers?.snippet ?? entity.identifiers?.description ?? entity.country
  const press = useRef<{ x: number; y: number; timer: ReturnType<typeof setTimeout> } | null>(null)
  const inspectedAt = useRef(0)
  useEffect(() => () => { if (press.current) clearTimeout(press.current.timer) }, [])
  function cancelPress() {
    if (press.current) clearTimeout(press.current.timer)
    press.current = null
  }
  function startPress(event: PointerEvent<HTMLElement>) {
    if (!mobile || event.pointerType !== 'touch' || (event.target as Element).closest('button, input, a, .nodrag')) return
    cancelPress()
    press.current = {
      x: event.clientX, y: event.clientY,
      timer: setTimeout(() => { press.current = null; inspectedAt.current = Date.now(); onInspect() }, 550),
    }
  }

  return (
    <article
      data-testid="board-entity-node"
      data-entity-id={entity.id}
      data-pinned={pinned}
      data-x={point.x}
      data-y={point.y}
      data-zoom-tier={compact ? 'compact' : full ? 'full' : 'preview'}
      className={`rounded-xl border-2 p-2 text-xs text-slate-900 shadow-sm ${blocked ? 'border-amber-500 bg-amber-50' : kind.tint} ${selected ? 'ring-2 ring-blue-600 ring-offset-1' : ''}`}
      onContextMenu={(event) => {
        event.preventDefault()
        event.stopPropagation()
        cancelPress()
        if (Date.now() - inspectedAt.current > 400) onInspect()
      }}
      onPointerDown={startPress}
      onPointerMove={(event) => {
        if (press.current && Math.hypot(event.clientX - press.current.x, event.clientY - press.current.y) >= 8) cancelPress()
      }}
      onPointerUp={cancelPress}
      onPointerCancel={cancelPress}
      onPointerLeave={cancelPress}
    >
      <BoardHandles />
      <div className="flex items-center gap-1">
        <span aria-hidden="true" className="shrink-0 font-bold">{kind.glyph}</span>
        <h3 title={title} className="min-w-0 flex-1 truncate font-semibold">{title}</h3>
        {pinned && <span aria-label="Pinned position" title="Pinned position">⌖</span>}
        {more > 0 && (
          <button type="button" aria-label={`Expand ${more} neighbors of ${title}`} data-testid="board-expand-neighbors" className="nodrag nopan rounded-full bg-white px-1.5 py-0.5 font-semibold" onClick={(event) => { event.stopPropagation(); onExpand() }}>
            +{more}
          </button>
        )}
        <button type="button" aria-label={`Inspect ${title}`} data-testid="board-inspect-node" className="nodrag nopan rounded px-1 text-base leading-none hover:bg-white" onClick={(event) => { event.stopPropagation(); onInspect() }}>⋯</button>
      </div>
      {blocked && (
        <div className="mt-1" data-testid="board-blocked-node">
          <p className="font-semibold text-amber-900">🔒 {node.ui_state === 'paywall' ? 'Paywall' : 'Blocked'}</p>
          {metadata.reason && <p className="line-clamp-2 text-[11px]" title={metadata.reason}>{metadata.reason}</p>}
        </div>
      )}
      {!compact && (
        <div className="mt-1 space-y-1">
          <div className="flex flex-wrap gap-1 text-[10px]">
            <span className="rounded bg-white px-1">{entity.schema_type}</span>
            {contested && <span data-testid="board-node-conflict" className="rounded bg-red-100 px-1 font-medium text-red-800">Contradiction</span>}
            {full && confidence != null && <span className="rounded bg-white px-1" title="Strongest linked thread confidence">{confidence}% link confidence</span>}
          </div>
          {preview && <ProjectPreview key={`${entity.source_document_id}:${metadata.clip_sha256 ?? ''}`} projectId={projectId} id={entity.id} />}
          {subtitle && <p className={`break-words text-slate-700 ${full ? 'line-clamp-2' : 'truncate'}`} title={subtitle}>{subtitle}</p>}
          {node.ui_state === 'loading' && <span>Loading evidence…</span>}
        </div>
      )}
      {metadata.clip_sha256 && (
        <p className="mt-1 truncate font-mono text-[10px]" data-testid="board-node-clip-hash" title={metadata.clip_sha256}>
          Clip SHA-256: {metadata.clip_sha256}
        </p>
      )}
      {blocked && (
        <>
          {metadata.primary_source_pivots?.length ? (
            <div className="nodrag nopan mt-1 text-[10px]">
              <p className="font-semibold">Primary-source pivots</p>
              <ul className="flex flex-wrap gap-x-2" aria-label="Primary-source pivot suggestions">
                {metadata.primary_source_pivots.map((source) => {
                  const url = primarySources.get(source)
                  return <li key={source}>{url ? <a href={url} target="_blank" rel="noreferrer" className="underline" onClick={(event) => event.stopPropagation()}>{source}</a> : source}</li>
                })}
              </ul>
            </div>
          ) : null}
          <ClipDropZone onClip={onClip} />
        </>
      )}
    </article>
  )
}
