import { useEffect, useRef, useState, type DragEvent } from 'react'

import { api } from '../api/client'
import type { Dataset, DatasetPreview, DocumentSummary, ViewSpec } from '../api/types'
import { useSheet } from '../lib/sheet'
import { liveStatusLabel } from '../lib/timeline'
import type { RunEntry, useProjectThread } from '../lib/useProjectThread'
import type { RunSession } from '../lib/useRun'
import { InvestigationBoard } from './investigation/InvestigationBoard'
import { RunCard } from './RunCard'
import { TrustDetails } from './TrustDrawer'
import { ViewCard } from './ViewCanvas'
import { TableView } from './views/TableView'

type StageMode = 'insights' | 'graph' | 'data'

const STAGE_MODES: { id: StageMode; label: string }[] = [
  { id: 'insights', label: 'Insights' },
  { id: 'graph', label: 'Evidence Graph' },
  { id: 'data', label: 'Data' },
]

const PRIMARY_KINDS = new Set(['chart', 'comparison_matrix', 'graph', 'ego_explorer'])

interface Props {
  projectId: string
  mobile: boolean
  webEnabled: boolean
  keyRevision: number
  datasets: Dataset[]
  documents: DocumentSummary[]
  runs: RunEntry[]
  sessions: Record<string, RunSession | undefined>
  selectedRun: string | null
  onSelectRun: (runId: string) => void
  thread: ReturnType<typeof useProjectThread>
  focusPrompt: boolean
  onPromptFocused: () => void
  onEndorsed: () => void
  onSourcesChanged: () => void
  onOpenActions: () => void
}

function BackingDataPane({
  projectId,
  datasets,
  views,
}: {
  projectId: string
  datasets: Dataset[]
  views: ViewSpec[]
}) {
  const inlineTable = views.find((v) => v.kind === 'table' && Array.isArray(v.spec.columns) && Array.isArray(v.spec.rows))
  const referencedDs = views.flatMap((v) => v.source_ids).filter((id) => id.startsWith('ds_'))
  const candidates = [
    ...datasets.filter((d) => referencedDs.includes(d.id)),
    ...datasets.filter((d) => !referencedDs.includes(d.id)),
  ]
  const [selectedId, setSelectedId] = useState<string>(candidates[0]?.id ?? '')
  const [previewState, setPreviewState] = useState<{ id: string; data: DatasetPreview | null; error: string | null } | null>(null)

  const effectiveId = candidates.some((d) => d.id === selectedId) ? selectedId : (candidates[0]?.id ?? '')
  const preview = effectiveId && previewState?.id === effectiveId ? previewState.data : null
  const error = effectiveId && previewState?.id === effectiveId ? previewState.error : null

  useEffect(() => {
    if (!effectiveId) return
    let live = true
    api.datasetPreview(effectiveId, projectId, 100).then(
      (res) => {
        if (live) setPreviewState({ id: effectiveId, data: res, error: null })
      },
      (e: unknown) => {
        if (live) setPreviewState({ id: effectiveId, data: null, error: e instanceof Error ? e.message : String(e) })
      },
    )
    return () => {
      live = false
    }
  }, [effectiveId, projectId])

  if (preview) {
    return (
      <div className="space-y-3" data-testid="stage-data-table">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-ink-muted">
          {candidates.length > 1 ? (
            <select
              aria-label="Select dataset"
              value={effectiveId}
              onChange={(e) => setSelectedId(e.target.value)}
              className="rounded-[var(--radius-control)] border border-border bg-surface px-2 py-1 text-xs text-ink"
            >
              {candidates.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} ({d.row_count.toLocaleString()} rows)
                </option>
              ))}
            </select>
          ) : (
            <span className="font-mono font-medium text-ink">{preview.name}</span>
          )}
          <span>
            Showing {preview.row_count.toLocaleString()} of {preview.total_rows.toLocaleString()} rows
          </span>
        </div>
        <div className="rounded-[var(--radius-card)] border border-border bg-surface p-3">
          <TableView columns={preview.columns} rows={preview.rows} />
        </div>
      </div>
    )
  }

  if (inlineTable) {
    return (
      <div className="rounded-[var(--radius-card)] border border-border bg-surface p-3" data-testid="stage-data-table">
        <TableView
          columns={inlineTable.spec.columns as string[]}
          rows={inlineTable.spec.rows as unknown[][]}
        />
      </div>
    )
  }

  return (
    <div className="rounded-[var(--radius-card)] border border-dashed border-border-strong bg-surface p-6 text-center text-sm text-ink-muted">
      {error ? (
        <p className="text-danger">{error}</p>
      ) : (
        <p>No structured dataset backs this visual yet.</p>
      )}
    </div>
  )
}

/**
 * State B (Active Insight Split-Workbench) inside Workspace:
 * - Desktop: collapsible left AnalysisRail (380px) + primary right InsightStage (flex-1)
 * - Mobile: InsightStage rendered on top, conversation/follow-up accessible in a bottom sheet.
 */
export function WorkspaceSplit({
  projectId,
  mobile,
  webEnabled,
  keyRevision,
  datasets,
  documents,
  runs,
  sessions,
  selectedRun,
  onSelectRun,
  thread,
  focusPrompt,
  onPromptFocused,
  onEndorsed,
  onSourcesChanged,
  onOpenActions,
}: Props) {
  const [stageMode, setStageMode] = useState<StageMode>('insights')
  const [railCollapsed, setRailCollapsed] = useState(false)
  const [railSheetOpen, setRailSheetOpen] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [uploadNote, setUploadNote] = useState<string | null>(null)
  const sheet = useSheet()
  const inputRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    if (!focusPrompt) return
    inputRef.current?.focus()
    onPromptFocused()
  }, [focusPrompt, onPromptFocused])

  useEffect(() => {
    if (!railSheetOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setRailSheetOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [railSheetOpen])

  const currentSession = selectedRun ? sessions[selectedRun] : undefined
  const current = currentSession?.state
  const views = current?.views ?? []
  const primaryViews = views.filter((v) => PRIMARY_KINDS.has(v.kind))
  const supportingViews = views.filter((v) => !PRIMARY_KINDS.has(v.kind))
  const statusPill = current ? liveStatusLabel(current) : null
  const provenance = current?.provenance ?? views.find((v) => v.provenance)?.provenance ?? null

  const onAsk = (text: string) => {
    thread.setPrompt(text)
    if (mobile) {
      setRailSheetOpen(true)
      requestAnimationFrame(() => inputRef.current?.focus())
    } else {
      setRailCollapsed(false)
      requestAnimationFrame(() => inputRef.current?.focus())
    }
  }

  const handleDrop = async (e: DragEvent) => {
    e.preventDefault()
    setDragging(false)
    const file = e.dataTransfer.files[0]
    if (!file) return
    try {
      const feed = /\.(xml|rss|atom)$/i.test(file.name)
      await api.upload(file, feed ? 'rss_news' : 'local_dataset', projectId)
      setUploadNote(`Added ${file.name}`)
      onSourcesChanged()
    } catch (err) {
      setUploadNote(err instanceof Error ? err.message : String(err))
    }
  }

  const verifyCurrent = () => {
    if (!provenance) return
    sheet.open('Verify sources & SQL', <TrustDetails provenance={provenance} />)
  }

  const railBody = (
    <div className="flex h-full min-h-0 flex-col" data-testid="analysis-rail">
      <div className="flex-1 space-y-3 overflow-y-auto p-3">
        {runs.map((run) => {
          const session = sessions[run.id]
          return (
            session && (
              <RunCard
                key={run.id}
                projectId={projectId}
                runId={run.id}
                prompt={run.prompt}
                selected={run.id === selectedRun}
                session={session}
                onSelect={() => onSelectRun(run.id)}
                onEndorsed={onEndorsed}
              />
            )
          )
        })}
      </div>

      <form
        onDragOver={(e) => {
          e.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => void handleDrop(e)}
        onSubmit={(e) => {
          e.preventDefault()
          void thread.ask(thread.prompt)
        }}
        className={`border-t border-border bg-surface p-3 ${dragging ? 'ring-2 ring-inset ring-brand' : ''}`}
      >
        {uploadNote && <p className="mb-1.5 text-[11px] text-brand">{uploadNote}</p>}
        <div className="flex gap-2">
          <textarea
            ref={inputRef}
            rows={2}
            data-testid="prompt-input"
            value={thread.prompt}
            onChange={(e) => thread.setPrompt(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                void thread.ask(thread.prompt)
              }
            }}
            placeholder="Ask a follow-up or drop data…"
            className="min-w-0 flex-1 resize-none rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-sm text-ink placeholder:text-ink-subtle focus:border-brand focus:outline-none"
          />
          <button
            type="submit"
            disabled={thread.busy || !thread.prompt.trim()}
            className="self-end rounded-[var(--radius-control)] bg-brand px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-hover disabled:opacity-40"
          >
            Ask
          </button>
        </div>
        {thread.error && <p className="mt-1 text-xs text-danger">{thread.error}</p>}
      </form>
    </div>
  )

  return (
    <main className="flex min-h-0 flex-1 flex-col overflow-hidden md:flex-row" data-testid="workspace-split">
      {/* Desktop collapsible Left AnalysisRail */}
      {!mobile && (
        <aside
          className={`flex min-h-0 shrink-0 flex-col border-r border-border bg-surface-subtle/50 transition-[width] ${
            railCollapsed ? 'w-12' : 'w-[380px]'
          }`}
          data-testid="pane-rail"
        >
          <div className="flex h-11 shrink-0 items-center justify-between border-b border-border px-2.5">
            {!railCollapsed && (
              <div className="flex min-w-0 items-center gap-2">
                <span className="text-xs font-semibold tracking-wide text-ink-muted uppercase">Analysis</span>
                {statusPill && (
                  <span
                    data-testid="rail-status-pill"
                    className="truncate rounded-full bg-brand-soft px-2 py-0.5 text-[11px] font-medium text-brand"
                  >
                    {statusPill}
                  </span>
                )}
              </div>
            )}
            <button
              type="button"
              aria-label={railCollapsed ? 'Expand analysis rail' : 'Collapse analysis rail'}
              onClick={() => setRailCollapsed((c) => !c)}
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[var(--radius-control)] text-ink-muted hover:bg-surface hover:text-ink"
            >
              {railCollapsed ? '›' : '‹'}
            </button>
          </div>
          {!railCollapsed && railBody}
        </aside>
      )}

      {/* Primary Right InsightStage (65–75% width desktop; full width on top on mobile) */}
      <section className="flex min-h-0 min-w-0 flex-1 flex-col bg-canvas" data-testid="insight-stage">
        <div className="flex h-11 shrink-0 items-center gap-2 border-b border-border bg-surface px-3 max-sm:px-2">
          <div
            role="tablist"
            aria-label="Stage view"
            className="inline-flex shrink-0 items-center gap-0.5 rounded-[var(--radius-control)] bg-surface-subtle p-0.5"
          >
            {STAGE_MODES.map((m) => {
              const active = stageMode === m.id
              return (
                <button
                  key={m.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-testid={`stage-mode-${m.id}`}
                  onClick={() => setStageMode(m.id)}
                  className={`whitespace-nowrap rounded-[calc(var(--radius-control)-2px)] px-2.5 py-1 text-xs font-medium transition-colors max-sm:px-2 ${
                    active ? 'bg-surface text-ink shadow-xs' : 'text-ink-muted hover:text-ink'
                  }`}
                >
                  {m.id === 'graph' ? (
                    <>
                      <span className="max-sm:hidden">Evidence Graph</span>
                      <span className="sm:hidden">Graph</span>
                    </>
                  ) : (
                    m.label
                  )}
                </button>
              )
            })}
          </div>

          <div className="ml-auto flex shrink-0 items-center gap-1.5">
            {provenance && (
              <button
                type="button"
                data-testid="stage-verify"
                onClick={verifyCurrent}
                className="whitespace-nowrap rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs font-medium text-ink-muted hover:border-brand hover:text-brand max-sm:px-2"
              >
                Verify
              </button>
            )}
            <button
              type="button"
              data-testid="stage-export-act"
              onClick={onOpenActions}
              className="whitespace-nowrap rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-subtle max-sm:px-2"
            >
              <span className="max-sm:hidden">Export / Act</span>
              <span className="sm:hidden">Act</span>
            </button>
          </div>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto p-4 max-md:p-3 max-md:pb-[calc(7.5rem+env(safe-area-inset-bottom))]">
          {stageMode === 'insights' && (
            <div className="space-y-4">
              {!views.length ? (
                <div className="flex min-h-48 flex-col items-center justify-center rounded-[var(--radius-card)] border border-dashed border-border-strong bg-surface p-8 text-center">
                  <p className="text-sm font-medium text-ink">
                    {statusPill ?? 'Visual insights will appear here'}
                  </p>
                  <p className="mt-1 text-xs text-ink-muted">
                    Every completed run organizes evidence and renders at least one visual view automatically.
                  </p>
                </div>
              ) : (
                <>
                  {primaryViews.map((view) => (
                    <ViewCard
                      key={view.id}
                      view={view}
                      citations={current?.citations}
                      onAsk={onAsk}
                      onPinWatch={onOpenActions}
                    />
                  ))}
                  {supportingViews.length > 0 && (
                    <div className="grid gap-4 lg:grid-cols-2">
                      {supportingViews.map((view) => (
                        <ViewCard
                          key={view.id}
                          view={view}
                          citations={current?.citations}
                          onAsk={onAsk}
                          onPinWatch={onOpenActions}
                        />
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          {stageMode === 'graph' && (
            <div className="h-[calc(100vh-11rem)] min-h-[420px]">
              <InvestigationBoard
                projectId={projectId}
                mobile={mobile}
                webEnabled={webEnabled}
                documents={documents}
                keyRevision={keyRevision}
                embedded
                onBack={() => setStageMode('insights')}
                onSourcesChanged={onSourcesChanged}
              />
            </div>
          )}

          {stageMode === 'data' && (
            <BackingDataPane projectId={projectId} datasets={datasets} views={views} />
          )}
        </div>
      </section>

      {/* Mobile bottom handle opening a live-updating AnalysisRail drawer */}
      {mobile && !railSheetOpen && (
        <button
          type="button"
          data-testid="mobile-rail-handle"
          onClick={() => setRailSheetOpen(true)}
          className="fixed inset-x-3 bottom-[calc(4rem+env(safe-area-inset-bottom))] z-30 flex h-11 items-center justify-between rounded-[var(--radius-card)] border border-border-strong bg-surface px-3.5 text-xs font-medium text-ink shadow-md md:hidden"
        >
          <span className="truncate">
            {statusPill ?? 'Conversation & follow-up'}
          </span>
          <span className="ml-2 shrink-0 text-brand">Open thread</span>
        </button>
      )}
      {mobile && railSheetOpen && (
        <div className="fixed inset-0 z-40 md:hidden" data-testid="mobile-rail-sheet">
          <div className="absolute inset-0 bg-ink/30" onClick={() => setRailSheetOpen(false)} />
          <section
            role="dialog"
            aria-modal="true"
            aria-label="Analysis & follow-up"
            className="absolute inset-x-0 bottom-0 flex h-[78vh] flex-col rounded-t-2xl border-t border-border bg-surface shadow-xl"
          >
            <div className="mx-auto mt-2 h-1 w-10 rounded-full bg-border-strong" />
            <header className="flex h-11 shrink-0 items-center justify-between border-b border-border px-4">
              <div className="flex min-w-0 items-center gap-2">
                <h2 className="text-sm font-semibold text-ink">Analysis</h2>
                {statusPill && (
                  <span className="truncate rounded-full bg-brand-soft px-2 py-0.5 text-[11px] font-medium text-brand">
                    {statusPill}
                  </span>
                )}
              </div>
              <button
                type="button"
                aria-label="Close thread"
                data-testid="mobile-rail-close"
                onClick={() => setRailSheetOpen(false)}
                className="flex h-9 w-9 items-center justify-center rounded-full text-ink-muted hover:bg-surface-subtle"
              >
                ✕
              </button>
            </header>
            <div className="min-h-0 flex-1">{railBody}</div>
          </section>
        </div>
      )}
    </main>
  )
}
