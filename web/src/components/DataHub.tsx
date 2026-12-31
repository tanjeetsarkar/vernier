import { useCallback, useEffect, useRef, useState } from 'react'

import { api } from '../api/client'
import type { Dataset, DlqRecord, DocumentSummary, PipelineRun, PipelineStage } from '../api/types'
import { SemanticPanel } from './SemanticPanel'

const STAGE_STYLE: Record<PipelineStage, string> = {
  queued: 'bg-surface-subtle text-ink-muted',
  acquiring: 'bg-brand-soft text-brand',
  validating: 'bg-brand-soft text-brand',
  indexing: 'bg-brand-soft text-brand',
  ready: 'bg-ok-soft text-ok',
  degraded: 'bg-warn-soft text-warn',
  failed: 'bg-danger-soft text-danger',
}

interface Props {
  projectId: string
  datasets: Dataset[]
  documents: DocumentSummary[]
  sourceError: string | null
  onChanged: () => void
  semanticKey: number
  onSemanticChanged: () => void
  onOpenLearning: () => void
}

/** Unified Data destination: sources, Medallion pipeline health, DLQ replay, and Metrics & Rules. */
export function DataHub({
  projectId,
  datasets,
  documents,
  sourceError,
  onChanged,
  semanticKey,
  onSemanticChanged,
  onOpenLearning,
}: Props) {
  const [subTab, setSubTab] = useState<'sources' | 'metrics'>('sources')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null)
  const [url, setUrl] = useState('')
  const [urlKind, setUrlKind] = useState<'web_url' | 'rss_news'>('web_url')
  const [openDs, setOpenDs] = useState<string | null>(null)
  const [runs, setRuns] = useState<PipelineRun[]>([])
  const [dlq, setDlq] = useState<DlqRecord[]>([])
  const [syncingId, setSyncingId] = useState<string | null>(null)
  const [replayingId, setReplayingId] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  const loadPipelineState = useCallback(() => {
    let live = true
    Promise.all([
      api.pipelineRuns(projectId, undefined, 50).catch(() => [] as PipelineRun[]),
      api.dlqRecords(undefined, false, 100).catch(() => [] as DlqRecord[]),
    ]).then(([pipelineRuns, dlqRows]) => {
      if (!live) return
      setRuns(pipelineRuns)
      setDlq(dlqRows)
    })
    return () => {
      live = false
    }
  }, [projectId])

  useEffect(() => loadPipelineState(), [loadPipelineState, datasets.length])

  const latestRunBySource = new Map<string, PipelineRun>()
  for (const run of runs) {
    if (!latestRunBySource.has(run.source_id)) latestRunBySource.set(run.source_id, run)
  }

  const runIngest = async (
    work: () => Promise<{ documents: unknown[]; datasets: unknown[]; skipped_duplicates: number; warnings: string[] }>,
  ) => {
    setBusy(true)
    setMessage(null)
    try {
      const r = await work()
      const parts = [
        r.datasets.length && `${r.datasets.length} dataset(s)`,
        r.documents.length && `${r.documents.length} document(s)`,
        r.skipped_duplicates && `${r.skipped_duplicates} duplicate(s) skipped`,
      ].filter(Boolean)
      setMessage({
        ok: true,
        text: `Added ${parts.join(', ') || 'nothing new'}${r.warnings.length ? ` — ${r.warnings.join('; ')}` : ''}`,
      })
      onChanged()
      loadPipelineState()
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally {
      setBusy(false)
    }
  }

  const upload = (file: File) => {
    const plugin = /\.(pdf|docx|pptx)$/i.test(file.name)
      ? 'docling_parser'
      : /\.(xml|rss|atom)$/i.test(file.name)
        ? 'rss_news'
        : 'local_dataset'
    void runIngest(() => api.upload(file, plugin, projectId))
  }

  const triggerSync = async (ds: Dataset) => {
    setSyncingId(ds.id)
    setMessage(null)
    try {
      const res = await api.syncPipeline(ds.id, projectId)
      setMessage({ ok: true, text: `Queued sync for ${ds.name} (run ${res.pipeline_run_id})` })
      loadPipelineState()
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally {
      setSyncingId(null)
    }
  }

  const replay = async (dlqId: string) => {
    setReplayingId(dlqId)
    setMessage(null)
    try {
      await api.replayDlq(dlqId, projectId)
      setMessage({ ok: true, text: `Queued replay for ${dlqId}` })
      loadPipelineState()
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally {
      setReplayingId(null)
    }
  }

  const empty = datasets.length === 0 && documents.length === 0

  return (
    <main
      className="mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col gap-5 overflow-y-auto px-4 py-6 max-md:pb-[calc(5.5rem+env(safe-area-inset-bottom))]"
      data-testid="data-hub"
    >
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink">Evidence &amp; Data</h1>
          <p className="text-xs text-ink-muted">Connected datasets, documents, feeds, pipeline health, DLQ quarantine, and trusted metrics.</p>
        </div>
        <div role="tablist" className="inline-flex rounded-[var(--radius-control)] bg-surface-subtle p-0.5">
          <button
            type="button"
            role="tab"
            aria-selected={subTab === 'sources'}
            data-testid="data-tab-sources"
            onClick={() => setSubTab('sources')}
            className={`rounded-[calc(var(--radius-control)-2px)] px-3 py-1 text-xs font-medium ${
              subTab === 'sources' ? 'bg-surface text-ink shadow-xs' : 'text-ink-muted hover:text-ink'
            }`}
          >
            Sources &amp; Health
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={subTab === 'metrics'}
            data-testid="data-tab-metrics"
            onClick={() => setSubTab('metrics')}
            className={`rounded-[calc(var(--radius-control)-2px)] px-3 py-1 text-xs font-medium ${
              subTab === 'metrics' ? 'bg-surface text-ink shadow-xs' : 'text-ink-muted hover:text-ink'
            }`}
          >
            Metrics &amp; Rules
          </button>
        </div>
      </header>

      {sourceError && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-xs text-danger">
          {sourceError}
        </p>
      )}

      {subTab === 'metrics' ? (
        <div className="space-y-4">
          <div className="flex justify-end">
            <button
              type="button"
              onClick={onOpenLearning}
              className="rounded-[var(--radius-control)] border border-border bg-surface px-3 py-1.5 text-xs font-medium text-ink hover:border-brand hover:text-brand"
            >
              Review System Learning
            </button>
          </div>
          <SemanticPanel projectId={projectId} refreshKey={semanticKey} onChanged={onSemanticChanged} />
        </div>
      ) : (
        <>
          <input
            ref={fileRef}
            type="file"
            className="hidden"
            accept=".csv,.tsv,.parquet,.json,.jsonl,.ndjson,.xml,.rss,.atom,.pdf,.docx"
            data-testid="upload-input"
            onChange={(e) => {
              const file = e.target.files?.[0]
              if (file) upload(file)
              e.target.value = ''
            }}
          />

          {/* Calm intake bar: max 3 primary controls */}
          <section className="rounded-[var(--radius-card)] border border-border bg-surface p-4">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => fileRef.current?.click()}
                className="h-9 rounded-[var(--radius-control)] bg-brand px-3.5 text-xs font-medium text-white hover:bg-brand-hover disabled:opacity-50"
              >
                Upload file
              </button>
              <form
                className="flex min-w-60 flex-1 items-center gap-1.5"
                onSubmit={(e) => {
                  e.preventDefault()
                  if (url.trim()) {
                    void runIngest(() => api.ingest(urlKind, { url: url.trim() }, projectId)).then(() => setUrl(''))
                  }
                }}
              >
                <select
                  aria-label="Source type"
                  className="h-9 rounded-[var(--radius-control)] border border-border bg-canvas px-2 text-xs text-ink"
                  value={urlKind}
                  onChange={(e) => setUrlKind(e.target.value as 'web_url' | 'rss_news')}
                >
                  <option value="web_url">Web page</option>
                  <option value="rss_news">RSS feed</option>
                </select>
                <input
                  className="h-9 min-w-0 flex-1 rounded-[var(--radius-control)] border border-border bg-canvas px-3 text-xs text-ink placeholder:text-ink-subtle focus:border-brand focus:outline-none"
                  placeholder="https://…"
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                />
                <button
                  type="submit"
                  disabled={busy || !url.trim()}
                  className="h-9 rounded-[var(--radius-control)] border border-border-strong bg-surface px-3 text-xs font-medium text-ink hover:bg-surface-subtle disabled:opacity-50"
                >
                  Add URL
                </button>
              </form>
            </div>
            {busy && <p className="mt-2 text-xs text-brand">Ingesting source…</p>}
            {message && (
              <p
                className={`mt-2 text-xs ${message.ok ? 'text-ok' : 'text-danger'}`}
                data-testid="ingest-message"
              >
                {message.text}
              </p>
            )}
          </section>

          {empty && (
            <div className="flex flex-col items-center justify-center rounded-[var(--radius-card)] border border-dashed border-border-strong bg-surface p-10 text-center">
              <p className="text-sm font-medium text-ink">No sources connected yet</p>
              <p className="mt-1 text-xs text-ink-muted">Upload a CSV, Parquet, JSON, or RSS feed, or paste a public URL above.</p>
              <button
                type="button"
                onClick={() => fileRef.current?.click()}
                className="mt-4 h-9 rounded-[var(--radius-control)] bg-brand px-4 text-xs font-medium text-white hover:bg-brand-hover"
              >
                Drop a file or paste a URL
              </button>
            </div>
          )}

          {datasets.length > 0 && (
            <section className="space-y-2">
              <h2 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">
                Datasets ({datasets.length})
              </h2>
              <ul className="space-y-2" data-testid="dataset-list">
                {datasets.map((ds) => {
                  const latest = latestRunBySource.get(ds.id)
                  const stage: PipelineStage = latest?.stage ?? 'ready'
                  return (
                    <li key={ds.id} className="rounded-[var(--radius-card)] border border-border bg-surface">
                      <div className="flex flex-wrap items-center gap-2 px-3.5 py-2.5 text-xs">
                        <button
                          type="button"
                          onClick={() => setOpenDs(openDs === ds.id ? null : ds.id)}
                          className="flex min-w-0 flex-1 items-center gap-2 text-left"
                        >
                          <span className="truncate font-mono font-medium text-ink">{ds.name}</span>
                          <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium capitalize ${STAGE_STYLE[stage]}`}>
                            {stage}
                          </span>
                        </button>
                        <span className="text-ink-subtle">{ds.row_count.toLocaleString()} rows</span>
                        <button
                          type="button"
                          disabled={syncingId === ds.id}
                          onClick={() => void triggerSync(ds)}
                          className="rounded-[var(--radius-control)] border border-border px-2 py-1 text-[11px] font-medium text-ink-muted hover:border-brand hover:text-brand disabled:opacity-50"
                        >
                          {syncingId === ds.id ? 'Syncing…' : 'Sync'}
                        </button>
                      </div>
                      {openDs === ds.id && (
                        <div className="overflow-x-auto border-t border-border">
                          <table className="w-full text-xs">
                            <tbody>
                              {ds.columns.map((c) => (
                                <tr key={c.name} className="border-b border-border/50 last:border-b-0">
                                  <td className="px-3.5 py-1.5 font-mono text-ink">{c.name}</td>
                                  <td className="px-2 py-1.5 text-ink-subtle">{c.dtype.toLowerCase()}</td>
                                  <td className="px-3.5 py-1.5 text-ink-muted" title={`${c.null_pct}% null`}>
                                    {c.min !== null && c.max !== null ? `${c.min} … ${c.max}` : `${c.distinct_count} distinct`}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </li>
                  )
                })}
              </ul>
            </section>
          )}

          {documents.length > 0 && (
            <section className="space-y-2">
              <h2 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">
                Documents ({documents.length})
              </h2>
              <ul className="divide-y divide-border rounded-[var(--radius-card)] border border-border bg-surface" data-testid="document-list">
                {documents.map((d) => (
                  <li key={d.id} className="flex items-center gap-3 px-3.5 py-2 text-xs">
                    <span className="min-w-0 flex-1 truncate font-medium text-ink" title={d.source_uri}>
                      {d.title}
                    </span>
                    <span className="shrink-0 text-ink-subtle">{d.source_plugin}</span>
                  </li>
                ))}
              </ul>
            </section>
          )}

          {dlq.length > 0 && (
            <section className="space-y-2" data-testid="dlq-panel">
              <h2 className="text-xs font-semibold uppercase tracking-wide text-warn">
                DLQ Quarantine ({dlq.length})
              </h2>
              <ul className="space-y-2">
                {dlq.map((rec) => (
                  <li key={rec.dlq_id} className="flex flex-wrap items-center gap-3 rounded-[var(--radius-card)] border border-warn/30 bg-warn-soft/40 px-3.5 py-2.5 text-xs">
                    <div className="min-w-0 flex-1">
                      <p className="font-mono font-medium text-ink">{rec.error_code}</p>
                      <p className="truncate text-ink-muted">{rec.error_detail}</p>
                    </div>
                    <button
                      type="button"
                      disabled={replayingId === rec.dlq_id}
                      onClick={() => void replay(rec.dlq_id)}
                      className="rounded-[var(--radius-control)] border border-border-strong bg-surface px-2.5 py-1 text-[11px] font-medium text-ink hover:border-brand hover:text-brand disabled:opacity-50"
                    >
                      {replayingId === rec.dlq_id ? 'Replaying…' : 'Replay'}
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </main>
  )
}
