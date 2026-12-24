import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'

import { api } from '../../api/client'
import { ENTITY_KINDS, type CanvasPosition, type CanvasView, type EntityKind } from '../../api/investigationTypes'
import type { DocumentSummary, PluginInfo } from '../../api/types'
import { hubNode, type EgoGraph } from '../../lib/egoGraph'
import { useSheet } from '../../lib/sheet'
import { EgoExplorerView } from '../views/EgoExplorerView'
import { InvestigationCanvas } from './InvestigationCanvas'
import { NodeDetails } from './NodeDetails'
import { SelectiveExpandSheet } from './SelectiveExpandSheet'

const button = 'min-h-9 rounded border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-800 hover:bg-slate-100'

export function InvestigationBoard({ projectId, mobile, webEnabled, documents, keyRevision, onBack, onSourcesChanged, embedded = false }: {
  projectId: string
  mobile: boolean
  webEnabled: boolean
  documents: DocumentSummary[]
  keyRevision: number
  onBack: () => void
  onSourcesChanged: () => void
  embedded?: boolean
}) {
  const sheet = useSheet()
  const [board, setBoard] = useState<CanvasView | null>(null)
  const [plugins, setPlugins] = useState<PluginInfo[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [focal, setFocal] = useState<string | null>(null)
  const [showCanvas, setShowCanvas] = useState(false)
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState('')
  const [expanded, setExpanded] = useState<Record<string, string[]>>({})
  const generation = useRef({ version: 0 })
  const refresh = useCallback(() => {
    const counter = generation.current
    const version = ++counter.version
    void api.board(projectId).then(
      (view) => { if (counter.version === version) { setBoard(view); setError('') } },
      (e: unknown) => { if (counter.version === version) setError(String(e)) },
    )
  }, [projectId])
  useEffect(() => {
    const counter = generation.current
    refresh()
    let live = true
    void api.plugins().then(
      (options) => { if (live) setPlugins(options) },
      (e: unknown) => { if (live) setError(String(e)) },
    )
    return () => { counter.version++; live = false }
  }, [refresh, keyRevision])

  const open = (id: string) => {
    if (!board) return
    const entity = board.entities.find((candidate) => candidate.id === id)
    const node = board.nodes.find((candidate) => candidate.entity_id === id)
    if (!entity || !node) return
    setSelectedId(id)
    sheet.open(entity.primary_name, <NodeDetails key={id} entity={entity} node={node}
      board={board} plugins={plugins} webEnabled={webEnabled} projectId={projectId}
      onChange={() => { refresh(); onSourcesChanged() }} />)
  }
  const onSave = useCallback(async (positions: CanvasPosition[]) => {
    await api.updateBoard(projectId, positions)
  }, [projectId])
  const onClip = (id: string, file: File) => {
    setError('')
    const content = file.type === 'text/html' ? file.text() : Promise.resolve(file)
    void content.then((value) => api.nodeClip(projectId, id, value)).then(
      () => { refresh(); onSourcesChanged() },
      (e: unknown) => setError(String(e)),
    )
  }
  const afterAdd = (id: string) => {
    setAdding(false)
    setFocal(id)
    setSelectedId(id)
    refresh()
  }
  const graph: EgoGraph = {
    nodes: board?.entities.map((entity) => ({
      id: entity.id, label: entity.primary_name, type: entity.schema_type,
      summary: board.contested_entity_ids.includes(entity.id) ? 'Contested evidence' : undefined,
    })) ?? [],
    edges: board?.links.map((edge) => ({
      source: edge.source_entity_id, target: edge.target_entity_id, relation: edge.relation,
      confidence: edge.confidence, evidence: edge.statement_ids,
    })) ?? [],
  }
  const root = focal && graph.nodes.some((node) => node.id === focal) ? focal : hubNode(graph)
  const current = selectedId && graph.nodes.some((node) => node.id === selectedId) ? selectedId : root
  const neighbors = current ? (board?.links ?? []).flatMap((edge) => {
    const other = edge.source_entity_id === current ? edge.target_entity_id
      : edge.target_entity_id === current ? edge.source_entity_id : null
    const entity = board?.entities.find((candidate) => candidate.id === other)
    return entity ? [{
      id: entity.id, label: entity.primary_name, kind: entity.schema_type, relation: edge.relation,
      degree: graph.edges.filter((entry) => entry.source === other || entry.target === other).length,
    }] : []
  }) : []
  const unique = [...new Map(neighbors.map((neighbor) => [neighbor.id, neighbor])).values()]
  const limited = unique.length > 15
  const allowed = new Set(current ? expanded[current] ?? [] : [])
  const egoGraph = !limited || !current ? graph : {
    ...graph, edges: graph.edges.filter((edge) => {
      if (edge.source === current) return allowed.has(edge.target)
      if (edge.target === current) return allowed.has(edge.source)
      return true
    }),
  }
  const expand = () => {
    if (!current) return
    sheet.open('Selective Expand', <SelectiveExpandSheet neighbors={unique} onConfirm={(ids) => {
      setExpanded((last) => ({ ...last, [current]: ids }))
      sheet.close()
    }} />)
  }
  const selectMobile = (id: string) => { setFocal(id); setSelectedId(id) }

  return (
    <main className={`flex min-h-0 min-w-0 flex-1 flex-col gap-2 overflow-y-auto ${embedded ? 'h-full p-0' : 'p-3 max-md:pb-[calc(4.5rem+env(safe-area-inset-bottom))] md:p-4'}`} data-testid="investigation-board">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h1 className="text-sm font-semibold text-ink">{embedded ? 'Evidence Graph' : 'Investigation Board'}</h1>
          <p className="text-xs text-ink-muted">Connect entities, compare evidence, and keep an auditable trail.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {!embedded && <button type="button" onClick={onBack} className={`${button} max-md:hidden`}>Back to workbench</button>}
          <button type="button" onClick={() => setAdding((last) => !last)} className={button} aria-expanded={adding}>Add entity</button>
          {mobile && <button type="button" onClick={() => setShowCanvas((last) => !last)} className={button}>{showCanvas ? 'Return to explorer' : 'Peek canvas'}</button>}
        </div>
      </header>
      {adding && <NewEntityForm projectId={projectId} documents={documents} onCreated={afterAdd} />}
      {error && <p role="alert" className="rounded border border-rose-200 bg-rose-50 p-2 text-sm text-rose-800">{error}</p>}
      {!board && !error && <p className="text-sm text-slate-500">Loading board…</p>}
      {board && board.entities.length === 0 && <p className="rounded border border-dashed border-slate-300 p-6 text-sm text-slate-600">Add an entity to start connecting evidence on this board.</p>}
      {board && ((mobile && showCanvas) || !mobile) && board.entities.length > 0 && (
        <InvestigationCanvas board={board} projectId={projectId} mobile={mobile} selectedId={selectedId}
          onInspect={open} onSave={onSave} onClip={onClip} />
      )}
      {board && mobile && !showCanvas && root && (
        <section className="min-w-0 space-y-2" aria-label="Mobile investigation explorer">
          <label className="block text-sm font-medium">Focal entity
            <select className="mt-1 w-full rounded border border-slate-300 bg-white p-2" value={current ?? root}
              onChange={(event) => selectMobile(event.target.value)}>
              {board.entities.map((entity) => <option key={entity.id} value={entity.id}>{entity.primary_name}</option>)}
            </select>
          </label>
          <EgoExplorerView key={root} graph={egoGraph} focal={root} onCurrent={setSelectedId} />
          <div className="flex flex-wrap gap-2">
            <button type="button" className={button} onClick={() => open(current ?? root)}>Inspect entity</button>
            {limited && <button type="button" className={button} onClick={expand}>
              {unique.length > allowed.size ? `+${unique.length - allowed.size} neighbors` : 'Filter neighbors'}
            </button>}
          </div>
        </section>
      )}
    </main>
  )
}

function NewEntityForm({ projectId, documents, onCreated }: {
  projectId: string
  documents: DocumentSummary[]
  onCreated: (id: string) => void
}) {
  const [busy, setBusy] = useState(false)
  const [type, setType] = useState<EntityKind>('Organization')
  const [error, setError] = useState('')
  const run = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const name = String(form.get('name') ?? '').trim()
    const value = String(form.get('identifier') ?? '').trim()
    const document = String(form.get('document') ?? '')
    setBusy(true)
    setError('')
    try {
      const item = await api.addEntity(projectId, {
        schema_type: type, primary_name: name, source_document_id: document || undefined,
        identifiers: value ? { [String(form.get('key'))]: value } : undefined,
      })
      onCreated(item.id)
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }
  const field = 'w-full rounded border border-slate-300 bg-white p-2'
  return (
    <form onSubmit={(event) => void run(event)} className="space-y-2 rounded border border-slate-200 bg-slate-50 p-3" aria-label="New entity">
      <fieldset disabled={busy} className="grid min-w-0 gap-2 text-sm sm:grid-cols-2 lg:grid-cols-4">
        <label>Type<select className={field} value={type} onChange={(event) => setType(event.target.value as EntityKind)}>
          {ENTITY_KINDS.map((kind) => <option key={kind}>{kind}</option>)}
        </select></label>
        <label>Entity name<input className={field} name="name" maxLength={300} required /></label>
        <label>Identifier type<select name="key" className={field}>
          {['cik', 'npi', 'domain', 'cin', 'din', 'lei', 'orcid', 'wikidata'].map((kind) => <option key={kind}>{kind}</option>)}
        </select></label>
        <label>Identifier (optional)<input className={field} name="identifier" maxLength={250} /></label>
        {['Media', 'Document'].includes(type) && (
          <label>Linked document<select name="document" className={field}>
            <option value="">None</option>
            {documents.map((document) => <option value={document.id} key={document.id}>{document.title}</option>)}
          </select></label>
        )}
      </fieldset>
      <button type="submit" className={button} disabled={busy}>Create entity</button>
      {error && <p role="alert" className="text-sm text-rose-800">{error}</p>}
    </form>
  )
}
