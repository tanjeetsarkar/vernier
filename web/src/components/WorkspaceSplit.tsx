import { useEffect, useRef, useState, type DragEvent } from 'react'

import { api } from '../api/client'
import type {
  LivingReport,
  OntologyExpandResponse,
  ReportExportFormat,
  ReportVersionSummary,
  ResearchPack,
  StageMode,
} from '../api/reportTypes'
import type { Dataset, DatasetPreview, ViewSpec } from '../api/types'
import { useSheet } from '../lib/sheet'
import { liveStatusLabel } from '../lib/timeline'
import type { RunEntry, useProjectThread } from '../lib/useProjectThread'
import type { RunSession } from '../lib/useRun'
import { useStickToBottom } from '../lib/useStickToBottom'
import { getCachedWorkspace, saveCachedWorkspace } from '../lib/workspaceSession'
import { OntologyCanvas } from './investigation/OntologyCanvas'
import { PlaybookSlashPicker } from './PlaybookSlashPicker'
import { ReportBlueprintDrawer } from './ReportBlueprintDrawer'
import { ReportCanvas } from './ReportCanvas'
import { ReportDiffView } from './ReportDiffView'
import { ModelSelectorPill } from './ModelSelectorPill'
import { RunCard } from './RunCard'
import { TrustDetails } from './TrustDrawer'
import { TableView } from './views/TableView'

interface Props {
  projectId: string
  mobile: boolean
  keyRevision: number
  datasets: Dataset[]
  runs: RunEntry[]
  sessions: Record<string, RunSession | undefined>
  selectedRun: string | null
  onSelectRun: (runId: string) => void
  onOntologyRunStarted: (res: OntologyExpandResponse) => void
  onOpenExtensions: () => void
  thread: ReturnType<typeof useProjectThread>
  focusPrompt: boolean
  onPromptFocused: () => void
  onEndorsed: () => void
  onSourcesChanged: () => void
  onOpenActions: () => void
  activeThreadId?: string | null
  initialStageMode?: StageMode
  initialReport?: LivingReport | null
  initialOntologyCount?: number
  onNewResearch?: () => void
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
      {error ? <p className="text-danger">{error}</p> : <p>No structured dataset backs this visual yet.</p>}
    </div>
  )
}

function facetSymbol(status: string): string {
  if (status === 'completed' || status === 'covered_locally') return '✓'
  if (status === 'pending') return '⟳'
  return '○'
}

/**
 * Active Insight Split-Workbench (v1.1):
 * - Left collapsible AnalysisRail: live research plan checklist, just-in-time pack suggestion,
 *   conversation cards, and docked follow-up input.
 * - Right InsightStage: Report (default) | Ontology · N | Data + Version pill + Export dropdown.
 */
export function WorkspaceSplit({
  projectId,
  mobile,
  keyRevision,
  datasets,
  runs,
  sessions,
  selectedRun,
  onSelectRun,
  onOntologyRunStarted,
  onOpenExtensions,
  thread,
  focusPrompt,
  onPromptFocused,
  onEndorsed,
  onSourcesChanged,
  onOpenActions,
  activeThreadId = null,
  initialStageMode,
  initialReport = null,
  initialOntologyCount,
  onNewResearch,
}: Props) {
  const [initialCached] = useState(() => getCachedWorkspace(projectId))
  const [stageOverride, setStageOverride] = useState<StageMode | null>(
    () => initialCached?.stageMode ?? null,
  )
  const stageMode: StageMode = stageOverride ?? initialStageMode ?? 'report'
  const [railCollapsed, setRailCollapsed] = useState<boolean>(
    () => initialCached?.railCollapsed ?? false,
  )
  const [railSheetOpen, setRailSheetOpen] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [uploadNote, setUploadNote] = useState<string | null>(null)

  const [reportState, setReportState] = useState<{
    key: string
    report: LivingReport | null
    versions: ReportVersionSummary[]
  } | null>(null)
  const [selectedVersion, setSelectedVersion] = useState<number | undefined>(undefined)
  const [expiredPatchKey, setExpiredPatchKey] = useState<string>('')
  const [dismissedBlocks, setDismissedBlocks] = useState<{ key: string; ids: Set<string> }>({
    key: '',
    ids: new Set(),
  })
  const [exportOpen, setExportOpen] = useState(false)
  const [exportBusy, setExportBusy] = useState(false)
  const [exportError, setExportError] = useState<string | null>(null)
  const [defaultExportFormat, setDefaultExportFormat] = useState<ReportExportFormat>('pdf')
  const [includeAppendix, setIncludeAppendix] = useState(true)
  const [showDiff, setShowDiff] = useState(false)
  const [bpRevision, setBpRevision] = useState(0)
  const [pendingSuggestionSlots, setPendingSuggestionSlots] = useState<Set<string>>(new Set())
  const [ontologyCount, setOntologyCount] = useState<number | null>(null)
  const [packs, setPacks] = useState<ResearchPack[]>([])
  const [dismissedPacks, setDismissedPacks] = useState<Set<string>>(new Set())

  const sheet = useSheet()
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const stageScrollRef = useRef<HTMLDivElement>(null)
  const scrollRestoredRef = useRef(false)
  const scrollTimerRef = useRef<number | null>(null)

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
  const statusPill = current ? liveStatusLabel(current) : null
  const provenance = current?.provenance ?? views.find((v) => v.provenance)?.provenance ?? null
  const reportPatchSeq = `${current?.lastReportPatch?.version ?? 0}:${current?.status ?? ''}`
  const reportFetchKey = `${projectId}:${keyRevision}:${bpRevision}:${reportPatchSeq}:${selectedVersion ?? 'latest'}`
  const report =
    reportState?.key === reportFetchKey
      ? reportState.report
      : (reportState?.report ?? initialReport ?? null)
  const versions =
    reportState?.key === reportFetchKey ? reportState.versions : (reportState?.versions ?? [])
  const reportLoading = reportState?.key !== reportFetchKey && report === null
  const displayedOntologyCount = ontologyCount ?? initialOntologyCount ?? 0
  const ontologySignal = `${current?.ontologyUpdate?.totalNodes ?? 0}:${current?.status ?? ''}`

  // Persist workspace view continuity in memory + localStorage.
  useEffect(() => {
    saveCachedWorkspace({
      projectId,
      activeThreadId,
      stageMode,
      railCollapsed,
      reportVersion: report?.version ?? null,
      scrollTop: scrollRestoredRef.current
        ? (stageScrollRef.current?.scrollTop ?? 0)
        : initialCached?.scrollTop,
      updatedAt: Date.now(),
    })
  }, [projectId, activeThreadId, stageMode, railCollapsed, report?.version, initialCached?.scrollTop])

  // Restore saved stage scroll position once content hydrates after a cold switch/reload.
  useEffect(() => {
    if (scrollRestoredRef.current) return
    const savedScroll = initialCached?.scrollTop ?? 0
    if (savedScroll <= 0) {
      scrollRestoredRef.current = true
      return
    }
    if (report || !reportLoading) {
      requestAnimationFrame(() => {
        if (stageScrollRef.current) stageScrollRef.current.scrollTop = savedScroll
        scrollRestoredRef.current = true
      })
    }
  }, [initialCached?.scrollTop, report, reportLoading])

  useEffect(() => {
    return () => {
      if (scrollTimerRef.current !== null) window.clearTimeout(scrollTimerRef.current)
    }
  }, [])

  const selectStageMode = (id: StageMode) => {
    setStageOverride(id)
    void api.patchProjectState(projectId, { stage_mode: id }).catch(() => {
      // silent background sync
    })
  }

  const onStageScroll = () => {
    if (!scrollRestoredRef.current) return
    if (scrollTimerRef.current !== null) window.clearTimeout(scrollTimerRef.current)
    scrollTimerRef.current = window.setTimeout(() => {
      saveCachedWorkspace({
        projectId,
        activeThreadId,
        stageMode,
        railCollapsed,
        reportVersion: report?.version ?? null,
        scrollTop: stageScrollRef.current?.scrollTop ?? 0,
        updatedAt: Date.now(),
      })
    }, 150)
  }

  // Load latest LivingReport (or chosen historical snapshot) + versions + pending locked suggestions.
  useEffect(() => {
    let live = true
    Promise.all([
      api.projectReport(projectId, selectedVersion).catch(() => null),
      api.reportVersions(projectId).catch(() => [] as ReportVersionSummary[]),
      api.reportDiffs(projectId, 10).catch(() => []),
    ]).then(([rep, vers, diffs]) => {
      if (!live) return
      setReportState({ key: reportFetchKey, report: rep, versions: vers })
      const pending = new Set<string>()
      for (const d of diffs) {
        for (const bd of d.block_diffs) {
          if (bd.change_type === 'locked_suggestion' && bd.status === 'pending') {
            pending.add(bd.slot_id)
          }
        }
      }
      setPendingSuggestionSlots(pending)
    })
    return () => {
      live = false
    }
  }, [projectId, selectedVersion, reportFetchKey])

  // Load ontology entity count for the live stage tab badge.
  useEffect(() => {
    let live = true
    api.projectOntology(projectId, { limit: 25 }).then(
      (res) => {
        if (live) setOntologyCount(res.total_nodes)
      },
      () => {
        // leave count unchanged on error
      },
    )
    return () => {
      live = false
    }
  }, [projectId, keyRevision, ontologySignal])

  // Load packs catalog for just-in-time suggestion pill.
  useEffect(() => {
    let live = true
    api.extensions().then(
      (res) => {
        if (live) setPacks(res.research_packs)
      },
      () => {
        // optional enhancement
      },
    )
    return () => {
      live = false
    }
  }, [keyRevision])

  // Highlight patched blocks for 10 seconds when report_patched arrives (derived without sync setState).
  const patchChangedKey =
    selectedVersion === undefined && current?.lastReportPatch
      ? `${current.lastReportPatch.version}:${current.lastReportPatch.changedBlockIds.join(',')}`
      : ''
  useEffect(() => {
    if (!patchChangedKey) return
    const id = window.setTimeout(() => setExpiredPatchKey(patchChangedKey), 10_000)
    return () => window.clearTimeout(id)
  }, [patchChangedKey])

  const highlightedBlockIds = (() => {
    if (!patchChangedKey || expiredPatchKey === patchChangedKey) return new Set<string>()
    const raw = current?.lastReportPatch?.changedBlockIds ?? []
    const hidden = dismissedBlocks.key === patchChangedKey ? dismissedBlocks.ids : new Set<string>()
    return new Set(raw.filter((bid) => !hidden.has(bid)))
  })()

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

  // Load user export defaults from My Preferences (Phase 1 -> Phase 4 link).
  useEffect(() => {
    let live = true
    api.mySettings().then(
      (me) => {
        if (!live) return
        setDefaultExportFormat(me.preferences.default_export_format)
        setIncludeAppendix(me.preferences.include_fact_check_appendix)
      },
      () => {
        // leave defaults when settings endpoint is unavailable
      },
    )
    return () => {
      live = false
    }
  }, [keyRevision])

  const handleExport = async (format: ReportExportFormat) => {
    setExportOpen(false)
    setExportError(null)
    if (!report) return
    setExportBusy(true)
    try {
      const file = await api.exportReport(projectId, format, {
        version: selectedVersion,
        includeFactCheckAppendix: includeAppendix,
      })
      const url = URL.createObjectURL(file.blob)
      const a = document.createElement('a')
      a.href = url
      a.download = file.filename
      a.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      setExportError(err instanceof Error ? err.message : String(err))
    } finally {
      setExportBusy(false)
    }
  }

  const suggestedPack = (() => {
    const planPackId = current?.researchPlan?.packId
    if (!planPackId || planPackId === 'general' || dismissedPacks.has(planPackId)) return null
    const match = packs.find((p) => p.pack_id === planPackId)
    if (!match || match.suggested_transforms.length === 0) return null
    return match
  })()

  const verifyCurrent = () => {
    if (!provenance) return
    sheet.open('Verify sources & SQL', <TrustDetails provenance={provenance} />)
  }

  const dismissHighlight = (blockId: string) => {
    setDismissedBlocks((prev) => {
      const nextIds = prev.key === patchChangedKey ? new Set(prev.ids) : new Set<string>()
      nextIds.add(blockId)
      return { key: patchChangedKey, ids: nextIds }
    })
  }

  const railScroll = useStickToBottom({
    pinKey: `${runs.length}:${railCollapsed}:${railSheetOpen}`,
  })

  const railBody = (
    <div className="flex h-full min-h-0 flex-col" data-testid="analysis-rail">
      <div className="relative flex min-h-0 flex-1 flex-col">
        <div
          ref={railScroll.scrollRef}
          onScroll={railScroll.onScroll}
          onWheel={railScroll.onWheel}
          onTouchStart={railScroll.onTouchStart}
          onPointerDown={railScroll.onPointerDown}
          onKeyDown={railScroll.onKeyDown}
          data-testid="analysis-rail-scroll"
          className="flex-1 overflow-y-auto p-3"
        >
          <div ref={railScroll.contentRef} className="space-y-3">
        {current?.researchPlan && (
          <div
            data-testid="research-plan-checklist"
            className="rounded-[var(--radius-card)] border border-border bg-surface p-2.5 text-xs"
          >
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <span className="font-semibold text-ink">
                Research angles · <span className="font-mono font-normal text-ink-muted">{current.researchPlan.packId}</span>
              </span>
              <button
                type="button"
                onClick={() => onAsk(`Add another angle to research on ${current.researchPlan?.subject ?? 'this topic'}: `)}
                className="font-medium text-brand hover:underline"
              >
                + Add angle
              </button>
            </div>
            <div className="flex flex-wrap gap-1">
              {current.researchPlan.facets.map((facet) => (
                <span
                  key={facet.facet_id}
                  className={`inline-flex items-center gap-1 rounded-[var(--radius-pill)] px-2 py-0.5 text-[11px] ${
                    facet.status === 'completed' || facet.status === 'covered_locally'
                      ? 'bg-ok-soft text-ok'
                      : facet.status === 'pending'
                        ? 'v-scanner-pill bg-brand-soft text-brand'
                        : 'bg-surface-subtle text-ink-muted'
                  }`}
                >
                  <span>{facetSymbol(facet.status)}</span>
                  <span className="max-w-44 truncate">{facet.label}</span>
                </span>
              ))}
            </div>
          </div>
        )}

        {suggestedPack && (
          <div
            data-testid="pack-suggestion-pill"
            className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-card)] border border-accent/40 bg-accent-soft/50 px-3 py-2 text-xs text-ink"
          >
            <span>
              <strong>{suggestedPack.name}</strong> pack matches this topic.
            </span>
            <span className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  if (!suggestedPack.enabled) {
                    void api.updatePack(suggestedPack.pack_id, { enabled: true }).then(() => onOpenExtensions())
                  } else {
                    onOpenExtensions()
                  }
                }}
                className="rounded-[var(--radius-control)] bg-accent px-2 py-0.5 font-medium text-white"
              >
                Enable &amp; enrich
              </button>
              <button
                type="button"
                onClick={() => setDismissedPacks((prev) => new Set(prev).add(suggestedPack.pack_id))}
                className="text-ink-muted hover:text-ink"
              >
                Dismiss
              </button>
            </span>
          </div>
        )}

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
        </div>
        {!railScroll.isAtBottom && (
          <button
            type="button"
            data-testid="rail-jump-bottom"
            onClick={() => railScroll.scrollToBottom('smooth')}
            className="absolute bottom-3 left-1/2 z-10 inline-flex -translate-x-1/2 items-center gap-1 rounded-full border border-border-strong bg-surface px-3 py-1 text-xs font-medium text-ink shadow-md transition-opacity hover:border-brand hover:text-brand"
          >
            <span aria-hidden>↓</span>
            <span>Latest</span>
          </button>
        )}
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
        <div className="relative flex gap-2">
          <PlaybookSlashPicker
            projectId={projectId}
            query={thread.prompt}
            onSelect={(insert) => {
              thread.setPrompt(insert)
              inputRef.current?.focus()
            }}
          />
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
            placeholder="Ask a follow-up to update this report & ontology…"
            className="min-w-0 flex-1 resize-none rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-sm text-ink placeholder:text-ink-subtle focus:border-brand focus:outline-none"
          />
          <div className="flex flex-col gap-1.5">
            <ModelSelectorPill
              value={thread.modelId}
              onChange={thread.setModelId}
              disabled={thread.busy}
              refreshKey={keyRevision}
            />
            <button
              type="submit"
              disabled={thread.busy || !thread.prompt.trim()}
              className="self-end rounded-[var(--radius-control)] bg-brand px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-hover disabled:opacity-40"
            >
              Ask
            </button>
          </div>
        </div>
        {thread.error && (
          <div
            role="alert"
            data-testid={thread.errorStatus === 429 ? 'budget-exceeded-banner' : 'thread-error-banner'}
            className={`mt-1.5 rounded-[var(--radius-control)] px-2.5 py-1.5 text-xs ${
              thread.errorStatus === 429
                ? 'border border-warn/40 bg-warn-soft text-warn'
                : 'text-danger'
            }`}
          >
            {thread.errorStatus === 429
              ? `Monthly quota reached: ${thread.error}. Adjust limits in Settings.`
              : thread.error}
          </div>
        )}
      </form>
    </div>
  )

  return (
    <main className="flex min-h-0 flex-1 flex-col overflow-hidden md:flex-row" data-testid="workspace-split">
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
            <div className="flex shrink-0 items-center gap-1">
              {!railCollapsed && onNewResearch && (
                <button
                  type="button"
                  data-testid="new-research-button"
                  title="Start a new research thread"
                  aria-label="New research"
                  onClick={onNewResearch}
                  className="rounded-[var(--radius-control)] border border-border bg-surface px-2 py-0.5 text-[11px] font-medium text-ink-muted hover:border-brand hover:text-brand"
                >
                  + New Research
                </button>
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
          </div>
          {!railCollapsed && railBody}
        </aside>
      )}

      <section className="flex min-h-0 min-w-0 flex-1 flex-col bg-canvas" data-testid="insight-stage">
        <div className="flex h-11 shrink-0 items-center gap-2 border-b border-border bg-surface px-3 max-sm:gap-1 max-sm:px-2">
          <div
            role="tablist"
            aria-label="Stage view"
            className="inline-flex shrink-0 items-center gap-0.5 rounded-[var(--radius-control)] bg-surface-subtle p-0.5"
          >
            {(['report', 'ontology', 'data'] as const).map((id) => {
              const active = stageMode === id
              return (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-testid={`stage-mode-${id}`}
                  onClick={() => selectStageMode(id)}
                  className={`whitespace-nowrap rounded-[calc(var(--radius-control)-2px)] px-2.5 py-1 text-xs font-medium transition-colors max-sm:px-2 ${
                    active ? 'bg-surface text-ink shadow-xs' : 'text-ink-muted hover:text-ink'
                  }`}
                >
                  {id === 'report' && 'Living Brief'}
                  {id === 'ontology' && (
                    <span>
                      Connections{displayedOntologyCount > 0 ? ` · ${displayedOntologyCount}` : ''}
                    </span>
                  )}
                  {id === 'data' && 'Evidence'}
                </button>
              )
            })}
          </div>

          <div className="ml-auto flex shrink-0 items-center gap-1.5 max-sm:gap-1">
            {stageMode === 'report' && (
              <button
                type="button"
                data-testid="report-outline-button"
                onClick={() =>
                  sheet.open(
                    'Report Outline & Blueprint',
                    <ReportBlueprintDrawer
                      projectId={projectId}
                      onSaved={() => setBpRevision((n) => n + 1)}
                      onClose={sheet.close}
                    />,
                  )
                }
                className="whitespace-nowrap rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs font-medium text-ink-muted hover:border-brand hover:text-brand max-sm:px-2"
              >
                Outline
              </button>
            )}
            {report && stageMode === 'report' && (
              <button
                type="button"
                data-testid="report-diff-toggle"
                aria-pressed={showDiff}
                onClick={() => setShowDiff((d) => !d)}
                className={`whitespace-nowrap rounded-[var(--radius-control)] border px-2.5 py-1 text-xs font-medium max-sm:px-2 ${
                  showDiff
                    ? 'border-brand bg-brand-soft text-brand'
                    : 'border-border bg-surface text-ink-muted hover:border-brand hover:text-brand'
                }`}
              >
                Changes{pendingSuggestionSlots.size > 0 ? ` · ${pendingSuggestionSlots.size}` : ''}
              </button>
            )}
            {versions.length > 0 && stageMode === 'report' && (
              <select
                aria-label="Report version"
                data-testid="report-version-select"
                value={selectedVersion ?? report?.version ?? versions[versions.length - 1]?.version ?? 1}
                onChange={(e) => {
                  const chosen = Number(e.target.value)
                  const latestVer = versions[versions.length - 1]?.version
                  setSelectedVersion(chosen === latestVer ? undefined : chosen)
                }}
                className="h-7 rounded-[var(--radius-control)] border border-border bg-surface px-1.5 font-mono text-[11px] text-ink"
              >
                {versions.map((v) => (
                  <option key={v.version} value={v.version}>
                    v{v.version}
                  </option>
                ))}
              </select>
            )}

            {report && stageMode === 'report' && (
              <div className="relative">
                <button
                  type="button"
                  data-testid="report-export-button"
                  disabled={exportBusy}
                  onClick={() => setExportOpen((o) => !o)}
                  className="whitespace-nowrap rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-subtle disabled:opacity-50 max-sm:px-2"
                >
                  {exportBusy ? 'Exporting…' : 'Export'}
                </button>
                {exportOpen && (
                  <div
                    role="menu"
                    data-testid="report-export-menu"
                    className="absolute right-0 z-20 mt-1 w-56 rounded-[var(--radius-control)] border border-border bg-surface p-1.5 text-xs shadow-md"
                  >
                    <label className="mb-1 flex cursor-pointer items-center gap-2 border-b border-border px-2 py-1.5 text-[11px] text-ink-muted">
                      <input
                        type="checkbox"
                        data-testid="export-appendix-toggle"
                        checked={includeAppendix}
                        onChange={(e) => setIncludeAppendix(e.target.checked)}
                        className="accent-brand"
                      />
                      <span>Include Fact-Check Appendix</span>
                    </label>
                    {(
                      [
                        ['pdf', 'PDF Document'],
                        ['docx', 'Word (.docx)'],
                        ['markdown', 'Markdown (.md)'],
                        ['html', 'HTML Report'],
                      ] as const
                    ).map(([fmt, label]) => (
                      <button
                        key={fmt}
                        type="button"
                        data-testid={`export-format-${fmt}`}
                        onClick={() => void handleExport(fmt)}
                        className="flex w-full items-center justify-between rounded px-2 py-1.5 text-left text-ink hover:bg-surface-subtle"
                      >
                        <span>{label}</span>
                        {defaultExportFormat === fmt && (
                          <span className="rounded bg-brand-soft px-1.5 py-0.5 text-[10px] font-medium text-brand">
                            Default
                          </span>
                        )}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {provenance && (
              <button
                type="button"
                data-testid="stage-verify"
                onClick={verifyCurrent}
                className="whitespace-nowrap rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs font-medium text-ink-muted hover:border-brand hover:text-brand max-sm:hidden"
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
              Act
            </button>
          </div>
        </div>

        <div
          ref={stageScrollRef}
          onScroll={onStageScroll}
          className="min-h-0 flex-1 overflow-y-auto p-4 max-md:p-3 max-md:pb-[calc(7.5rem+env(safe-area-inset-bottom))]"
        >
          <div key={stageMode} className="v-stage-transition">
            {exportError && stageMode === 'report' && (
              <div
                role="alert"
                data-testid="report-export-error"
                className="mb-3 flex items-center justify-between gap-2 rounded-[var(--radius-control)] border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger"
              >
                <span>Export failed: {exportError}</span>
                <button
                  type="button"
                  aria-label="Dismiss export error"
                  onClick={() => setExportError(null)}
                  className="font-semibold hover:underline"
                >
                  ×
                </button>
              </div>
            )}
            {stageMode === 'report' && showDiff && report ? (
              <ReportDiffView
                projectId={projectId}
                versions={versions}
                latestVersion={report.version}
                onSuggestionChanged={() => setBpRevision((n) => n + 1)}
              />
            ) : stageMode === 'report' ? (
              <ReportCanvas
                projectId={projectId}
                report={report}
                loading={reportLoading}
                highlightedBlockIds={highlightedBlockIds}
                onDismissHighlight={dismissHighlight}
                runViews={views}
                citations={current?.citations}
                provenance={provenance}
                statusPill={statusPill}
                onAsk={onAsk}
                onOpenOntology={() => selectStageMode('ontology')}
                onPinWatch={onOpenActions}
                pendingSuggestionSlots={pendingSuggestionSlots}
                onOpenDiff={() => setShowDiff(true)}
              />
            ) : null}

            {stageMode === 'ontology' && (
              <div className="h-[calc(100vh-11rem)] min-h-[420px]">
                <OntologyCanvas
                  projectId={projectId}
                  refreshKey={keyRevision + (current?.ontologyUpdate?.totalNodes ?? 0)}
                  onRunStarted={onOntologyRunStarted}
                />
              </div>
            )}

            {stageMode === 'data' && (
              <BackingDataPane projectId={projectId} datasets={datasets} views={views} />
            )}
          </div>
        </div>
      </section>

      {mobile && !railSheetOpen && (
        <button
          type="button"
          data-testid="mobile-rail-handle"
          onClick={() => setRailSheetOpen(true)}
          className="fixed inset-x-3 bottom-[calc(4rem+env(safe-area-inset-bottom))] z-30 flex h-11 items-center justify-between rounded-[var(--radius-card)] border border-border-strong bg-surface px-3.5 text-xs font-medium text-ink shadow-md md:hidden"
        >
          <span className="truncate">{statusPill ?? 'Conversation & follow-up'}</span>
          <span className="ml-2 shrink-0 text-brand">Open thread</span>
        </button>
      )}
      {mobile && railSheetOpen && (
        <div className="fixed inset-0 z-50 md:hidden" data-testid="mobile-rail-sheet">
          <div className="absolute inset-0 bg-ink/30" onClick={() => setRailSheetOpen(false)} />
          <section
            role="dialog"
            aria-modal="true"
            aria-label="Analysis & follow-up"
            className="absolute inset-x-0 bottom-0 flex h-[78dvh] max-h-[82dvh] flex-col rounded-t-2xl border-t border-border bg-surface pb-[env(safe-area-inset-bottom)] shadow-xl"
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
