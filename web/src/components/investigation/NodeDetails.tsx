import { useEffect, useState, type FormEvent } from 'react'

import { api } from '../../api/client'
import type {
  BoardEntity, CanvasNode, CanvasView, EvidenceCandidate, EvidenceDocument, Statement,
} from '../../api/investigationTypes'
import type { PluginInfo } from '../../api/types'
import { TransformPanel } from './TransformPanel'

const PIVOTS: Record<string, string> = {
  'SEC EDGAR': 'https://www.sec.gov/edgar/search/',
  CourtListener: 'https://www.courtlistener.com/',
  OpenAlex: 'https://openalex.org/',
}

export function NodeDetails({ entity, node, projectId, board, plugins, webEnabled, onChange, evidenceQuotes, onResearchDeeper }: {
  entity: BoardEntity
  node: CanvasNode
  projectId: string
  board: CanvasView
  plugins: PluginInfo[]
  webEnabled: boolean
  onChange: () => void
  evidenceQuotes?: { quote: string; source_id: string }[]
  onResearchDeeper?: () => void
}) {
  const [statements, setStatements] = useState<Statement[]>([])
  const [candidates, setCandidates] = useState<EvidenceCandidate[]>([])
  const [document, setDocument] = useState<EvidenceDocument | null>(null)
  const [snapshot, setSnapshot] = useState(board)
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [dropActive, setDropActive] = useState(false)
  const blocked = !document && (node.ui_state === 'blocked' || node.ui_state === 'paywall')
  const refresh = () => { setRevision((current) => current + 1); onChange() }
  useEffect(() => {
    let live = true
    Promise.all([api.statements(projectId, entity.id), api.resolutionCandidates(projectId, entity.id)]).then(
      ([evidence, matches]) => { if (live) { setStatements(evidence); setCandidates(matches) } },
      (e: unknown) => { if (live) setError(String(e)) },
    )
    if (node.ui_meta.resolved_document_id) {
      void api.document(node.ui_meta.resolved_document_id, projectId).then(
        (clip) => { if (live) setDocument(clip) },
        (e: unknown) => { if (live) setError(String(e)) },
      )
    }
    if (revision > 0) {
      void api.board(projectId).then(
        (updated) => { if (live) setSnapshot(updated) },
        (e: unknown) => { if (live) setError(String(e)) },
      )
    }
    return () => { live = false }
  }, [entity.id, node.ui_meta.resolved_document_id, projectId, revision])

  const mutate = async (operation: () => Promise<unknown>) => {
    setBusy(true)
    setError('')
    try {
      await operation()
      refresh()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }
  const saveClip = (value: string | File) => mutate(async () => {
    const clip = await api.nodeClip(projectId, entity.id, value)
    setDocument(clip.document)
  })
  const relation = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    void mutate(() => api.addBoardLink(projectId, {
      source_entity_id: entity.id, target_entity_id: String(form.get('target')),
      relation: String(form.get('relation')), epistemic_status: 'inferred',
    }))
  }
  const otherEntities = snapshot.entities.filter((item) => item.id !== entity.id)
  const linked = snapshot.judgements.filter((item) => item.entity_a === entity.id || item.entity_b === entity.id)
  const label = (id: string) => snapshot.entities.find((item) => item.id === id)?.primary_name ?? id
  return (
    <div className="min-w-0 space-y-4">
      <p className="text-xs font-medium tracking-wide text-slate-500 uppercase">{entity.schema_type}{entity.country ? ` · ${entity.country}` : ''}</p>
      {error && <p role="alert" className="break-words text-sm text-rose-700">{error}</p>}
      {blocked && (
        <section className="space-y-2 rounded-lg border border-amber-300 bg-amber-50 p-3" data-testid="manual-clip-card">
          <h3 className="font-semibold text-amber-950">{node.ui_state === 'paywall' ? 'Paywall' : 'Source blocked'}</h3>
          <p className="text-xs text-amber-900">{node.ui_meta.reason?.replaceAll('_', ' ')} · Attach a copy you may provide.</p>
          <div className="flex flex-wrap gap-2">
            {node.ui_meta.primary_source_pivots?.filter((name) => PIVOTS[name]).map((name) => (
              <a key={name} href={PIVOTS[name]} target="_blank" rel="noreferrer"
                className="rounded bg-white px-2 py-1 text-xs text-sky-800 underline">{name}</a>
            ))}
          </div>
          <label className={`block rounded border border-dashed p-2 text-sm ${dropActive ? 'border-sky-700 bg-sky-50' : 'border-amber-400'}`}
            onDragOver={(event) => { event.preventDefault(); setDropActive(true) }}
            onDragLeave={() => setDropActive(false)}
            onDrop={(event) => {
              event.preventDefault()
              setDropActive(false)
              const file = event.dataTransfer.files[0]
              if (file && !busy) void saveClip(file)
            }}>
            Drop PDF or screenshot
            <input type="file" disabled={busy} accept=".pdf,image/png,image/jpeg,image/webp" data-testid="manual-clip-file"
              className="mt-1 block w-full text-xs" onChange={(event) => {
                const file = event.currentTarget.files?.[0]
                if (file) void saveClip(file)
              }} />
          </label>
          <form className="space-y-2" onSubmit={(event) => {
            event.preventDefault()
            const html = new FormData(event.currentTarget).get('html')
            if (typeof html === 'string' && html.trim()) void saveClip(html)
          }}>
            <label className="block text-sm">Paste HTML
              <textarea required name="html" className="mt-1 block w-full rounded border border-amber-400 bg-white px-2 py-1" rows={3} />
            </label>
            <button type="submit" disabled={busy} className="rounded bg-amber-800 px-3 py-1.5 text-sm text-white">Save clip</button>
          </form>
        </section>
      )}
      {document && (
        <section data-testid="manual-clip-result" className="space-y-1 rounded border border-emerald-200 bg-emerald-50 p-3 text-sm">
          <h3 className="font-semibold">Manual clip saved</h3>
          <p>{document.title}</p>
          <p className="text-xs text-slate-700">
            {document.metadata.content_type}
            {document.metadata.page_count ? ` · ${document.metadata.page_count} page(s)` : ''}
            {document.metadata.width && document.metadata.height ? ` · ${document.metadata.width} × ${document.metadata.height}` : ''}
          </p>
          <p className="line-clamp-4 break-words text-xs text-slate-600">{document.content_md.split('\n\nManual clip from ')[0]}</p>
        </section>
      )}
      <TransformPanel entity={entity} projectId={projectId} plugins={plugins} webEnabled={webEnabled} onChange={refresh} />
      {onResearchDeeper && (
        <button
          type="button"
          data-testid="node-research-deeper"
          onClick={onResearchDeeper}
          className="w-full rounded-[var(--radius-control)] bg-brand px-3 py-2 text-sm font-medium text-white hover:bg-brand-hover"
        >
          Research deeper on &ldquo;{entity.primary_name}&rdquo;
        </button>
      )}
      {evidenceQuotes && evidenceQuotes.length > 0 && (
        <section className="space-y-1.5" data-testid="node-evidence-quotes">
          <h3 className="font-semibold">Source quotes</h3>
          {evidenceQuotes.map((item, idx) => (
            <blockquote key={idx} className="rounded border-l-2 border-border-strong bg-surface-subtle p-2 text-xs text-ink-muted">
              &ldquo;{item.quote}&rdquo;
              <span className="mt-0.5 block text-[10px] text-ink-subtle">Source: {item.source_id}</span>
            </blockquote>
          ))}
        </section>
      )}
      <section>
        <h3 className="mb-1 font-semibold">Evidence</h3>
        {statements.length === 0 && <p className="text-sm text-slate-500">No statements yet.</p>}
        <ul className="space-y-1">
          {statements.map((statement) => (
            <li key={statement.id} className="rounded border border-slate-200 p-2 break-words">
              <span className="text-sm"><strong>{statement.prop.replaceAll('_', ' ')}:</strong> {statement.value}</span>
              {statement.opinion_state === 'contested' && <span className="ml-2 rounded bg-rose-100 px-1 text-xs text-rose-800">Contested</span>}
              <p className="text-xs text-slate-500">{statement.source_dataset} · {statement.confidence}%</p>
            </li>
          ))}
        </ul>
      </section>
      {otherEntities.length > 0 && (
        <details className="space-y-2 rounded border border-slate-200 p-2">
          <summary className="cursor-pointer text-sm font-medium">Link to another node</summary>
          <form onSubmit={relation} className="space-y-2">
            <label className="block text-sm">Target
              <select name="target" className="w-full rounded border border-slate-300 p-1.5">
                {otherEntities.map((item) => <option key={item.id} value={item.id}>{item.primary_name}</option>)}
              </select>
            </label>
            <label className="block text-sm">Relation
              <input required maxLength={100} name="relation" className="w-full rounded border border-slate-300 p-1.5" />
            </label>
            <button type="submit" disabled={busy} className="rounded bg-slate-700 px-3 py-1.5 text-sm text-white">Add link</button>
          </form>
        </details>
      )}
      {(candidates.length > 0 || linked.length > 0) && (
        <section className="space-y-2">
          <h3 className="font-semibold">Identity resolution</h3>
          {candidates.map((match) => (
            <div key={match.entity_id} className="rounded border border-slate-200 p-2 text-sm">
              <strong>{label(match.entity_id)}</strong>
              <p className="text-xs text-slate-600">{match.reason}</p>
              <div className="mt-1 flex flex-wrap gap-2">
                {(['POSITIVE', 'NEGATIVE', 'UNSURE'] as const).map((decision) => (
                  <button type="button" key={decision} disabled={busy} className="rounded border border-slate-300 px-2 py-1"
                    onClick={() => void mutate(() => api.entityJudgement(projectId, {
                      entity_a: entity.id, entity_b: match.entity_id, decision, reason: 'Reviewed on the investigation board',
                    }))}>
                    {{ POSITIVE: 'Same entity', NEGATIVE: 'Different entities', UNSURE: 'Unsure' }[decision]}
                  </button>
                ))}
              </div>
            </div>
          ))}
          {linked.map((item) => (
            <div className="flex min-w-0 items-center gap-2 text-sm" key={`${item.entity_a}:${item.entity_b}`}>
              <p className="flex-1 truncate">{label(item.entity_a === entity.id ? item.entity_b : item.entity_a)} · {item.decision.toLowerCase()}</p>
              <button type="button" disabled={busy} className="rounded border border-slate-300 px-2 py-1"
                onClick={() => void mutate(() => api.undoJudgement(projectId, item.entity_a, item.entity_b))}>Undo</button>
            </div>
          ))}
        </section>
      )}
    </div>
  )
}
