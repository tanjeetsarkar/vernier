import { useCallback, useEffect, useRef, useState } from 'react'

import { api } from '../api/client'
import type { Playbook } from '../api/learningTypes'
import type { OntologyExpandResponse, ProjectSessionState } from '../api/reportTypes'
import type { ApprovalRequest, Dataset, DocumentSummary } from '../api/types'
import { useSheet } from '../lib/sheet'
import { useProjectThread, type RunEntry } from '../lib/useProjectThread'
import { useRun, type RunSession } from '../lib/useRun'
import { getCachedWorkspace, saveCachedWorkspace } from '../lib/workspaceSession'
import { ActionHub } from './ActionHub'
import { AskSurface } from './AskSurface'
import { DataHub } from './DataHub'
import { ExtensionsCatalog } from './ExtensionsCatalog'
import { InvestigationBoard } from './investigation/InvestigationBoard'
import { LearningDrawer } from './LearningDrawer'
import { MobileNav } from './MobileNav'
import type { Destination } from './WorkspaceBar'
import { WorkspaceSplit } from './WorkspaceSplit'

interface Props {
  projectId: string
  active: boolean
  mobile: boolean
  destination: Destination
  onNavigate: (destination: Destination) => void
  onPendingApprovals: (projectId: string, count: number) => void
  keyRevision: number
  webEnabled: boolean
  onProjectsChanged: () => void
  learningRequest: { projectId: string } | null
  boardRequest: { projectId: string; seq: number } | null
  extensionsRequest: { projectId: string; seq: number } | null
  onOpenExtensions: () => void
}

interface SubscriptionProps {
  runId: string
  projectId: string
  onUpdate: (runId: string, session: RunSession) => void
  onCompleted: () => void
}

function RunSubscription({ runId, projectId, onUpdate, onCompleted }: SubscriptionProps) {
  const { state, decide, cancel } = useRun(runId, projectId)
  useEffect(() => onUpdate(runId, { state, decide, cancel }), [runId, state, decide, cancel, onUpdate])
  useEffect(() => {
    if (state.status === 'completed') onCompleted()
  }, [state.status, onCompleted])
  return null
}

/** Visited projects keep their thread and stream subscriptions mounted, rendering only the active one. */
export function ProjectWorkbench({
  projectId,
  active,
  mobile,
  destination,
  onNavigate,
  onPendingApprovals,
  keyRevision,
  webEnabled,
  onProjectsChanged,
  learningRequest,
  boardRequest,
  extensionsRequest,
  onOpenExtensions,
}: Props) {
  const [sources, setSources] = useState<{ datasets: Dataset[]; documents: DocumentSummary[] }>({
    datasets: [],
    documents: [],
  })
  const [sourceError, setSourceError] = useState<string | null>(null)
  const [sourceRevision, setSourceRevision] = useState(0)
  const [semanticRevision, setSemanticRevision] = useState(0)
  const [serverApprovals, setServerApprovals] = useState<ApprovalRequest[]>([])
  const [runs, setRuns] = useState<RunEntry[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [sessions, setSessions] = useState<Record<string, RunSession | undefined>>({})
  const [seenViews, setSeenViews] = useState<Record<string, number>>({})
  const [focusPrompt, setFocusPrompt] = useState(false)
  const [boardClosedForSeq, setBoardClosedForSeq] = useState(0)
  const [initialCached] = useState(() => getCachedWorkspace(projectId))
  const [hydrated, setHydrated] = useState<{ done: boolean; state: ProjectSessionState | null }>({
    done: false,
    state: null,
  })
  const [activeThreadId, setActiveThreadId] = useState<string | null>(
    initialCached?.activeThreadId ?? null,
  )
  const [newResearchMode, setNewResearchMode] = useState(false)
  const localUserStarted = useRef(false)
  const { open } = useSheet()
  const handledLearning = useRef<typeof learningRequest>(null)
  const handledExtensions = useRef<typeof extensionsRequest>(null)
  const standaloneBoard = Boolean(boardRequest && boardRequest.seq > boardClosedForSeq)

  useEffect(() => {
    if (!active) return
    let live = true
    Promise.all([
      api.datasets(projectId),
      api.documents(projectId),
      api.approvals(projectId, 'pending').catch(() => [] as ApprovalRequest[]),
    ]).then(
      ([datasets, documents, pending]) => {
        if (!live) return
        setSources({ datasets, documents })
        setServerApprovals(pending)
        setSourceError(null)
      },
      (e: unknown) => {
        if (live) setSourceError(String(e))
      },
    )
    return () => {
      live = false
    }
  }, [active, projectId, keyRevision, sourceRevision])

  const onStarted = useCallback(
    (run: RunEntry) => {
      localUserStarted.current = true
      setNewResearchMode(false)
      if (run.threadId) {
        setActiveThreadId(run.threadId)
        const prev = getCachedWorkspace(projectId)
        saveCachedWorkspace({
          projectId,
          activeThreadId: run.threadId,
          stageMode: prev?.stageMode ?? 'report',
          railCollapsed: prev?.railCollapsed ?? false,
          reportVersion: prev?.reportVersion ?? null,
          scrollTop: prev?.scrollTop,
          updatedAt: Date.now(),
        })
      }
      setRuns((prev) => (prev.some((r) => r.id === run.id) ? prev : [...prev, run]))
      setSelected(run.id)
      if (boardRequest) setBoardClosedForSeq(boardRequest.seq)
      onNavigate('workspace')
      onProjectsChanged()
    },
    [boardRequest, onNavigate, onProjectsChanged, projectId],
  )
  const thread = useProjectThread(projectId, onStarted)
  const { runPlaybook, setThreadId } = thread

  // Hydrate active thread, report, stage mode, and run list from GET /v1/projects/{id}/state.
  useEffect(() => {
    let live = true
    api.projectState(projectId).then(
      (res) => {
        if (!live) return
        if (!localUserStarted.current) {
          setActiveThreadId(res.active_thread_id)
          setThreadId(res.active_thread_id)
          const restored: RunEntry[] = res.messages.map((m) => ({
            id: m.run_id,
            prompt: m.prompt,
            threadId: m.thread_id,
          }))
          if (restored.length > 0) {
            setRuns((prev) => {
              const known = new Set(prev.map((r) => r.id))
              const missing = restored.filter((r) => !known.has(r.id))
              return missing.length > 0 ? [...missing, ...prev] : prev
            })
            setSelected((cur) => cur ?? restored[restored.length - 1].id)
          }
          const prev = getCachedWorkspace(projectId)
          saveCachedWorkspace({
            projectId,
            activeThreadId: res.active_thread_id,
            stageMode: prev?.stageMode ?? res.stage_mode,
            railCollapsed: prev?.railCollapsed ?? false,
            reportVersion: res.report?.version ?? prev?.reportVersion ?? null,
            scrollTop: prev?.scrollTop,
            updatedAt: Date.now(),
          })
        }
        setHydrated({ done: true, state: res })
      },
      () => {
        if (live) setHydrated({ done: true, state: null })
      },
    )
    return () => {
      live = false
    }
  }, [projectId, setThreadId])
  const startPlaybook = useCallback(
    async (playbook: Playbook) => {
      await runPlaybook(playbook)
      onNavigate('workspace')
    },
    [onNavigate, runPlaybook],
  )
  useEffect(() => {
    if (!active || !learningRequest || learningRequest === handledLearning.current) return
    handledLearning.current = learningRequest
    open(
      'System Learning',
      <LearningDrawer
        key={projectId}
        projectId={projectId}
        onRun={startPlaybook}
        onProjectsChanged={onProjectsChanged}
      />,
    )
  }, [active, learningRequest, open, onProjectsChanged, projectId, startPlaybook])

  useEffect(() => {
    if (!active || !extensionsRequest || extensionsRequest === handledExtensions.current) return
    handledExtensions.current = extensionsRequest
    open('Extensions & Research Packs', <ExtensionsCatalog />)
  }, [active, extensionsRequest, open])

  const onOntologyRunStarted = useCallback(
    (res: OntologyExpandResponse) => {
      localUserStarted.current = true
      setNewResearchMode(false)
      setActiveThreadId(res.thread_id)
      setThreadId(res.thread_id)
      const prev = getCachedWorkspace(projectId)
      saveCachedWorkspace({
        projectId,
        activeThreadId: res.thread_id,
        stageMode: prev?.stageMode ?? 'ontology',
        railCollapsed: prev?.railCollapsed ?? false,
        reportVersion: prev?.reportVersion ?? null,
        scrollTop: prev?.scrollTop,
        updatedAt: Date.now(),
      })
      const entry: RunEntry = {
        id: res.run_id,
        prompt: `Research deeper on "${res.label}"`,
        threadId: res.thread_id,
      }
      setRuns((prevRuns) => (prevRuns.some((r) => r.id === entry.id) ? prevRuns : [...prevRuns, entry]))
      setSelected(entry.id)
      onNavigate('workspace')
      onProjectsChanged()
    },
    [onNavigate, onProjectsChanged, projectId, setThreadId],
  )

  const handleNewResearch = useCallback(() => {
    // Local-only until user submits a prompt so cancelling/switching preserves prior session.
    localUserStarted.current = true
    setNewResearchMode(true)
    setActiveThreadId(null)
    setThreadId(null)
  }, [setThreadId])

  const onUpdate = useCallback((runId: string, session: RunSession) => {
    setSessions((prev) => ({ ...prev, [runId]: session }))
  }, [])
  const onSourcesChanged = useCallback(() => {
    setSourceRevision((n) => n + 1)
    onProjectsChanged()
  }, [onProjectsChanged])
  const onSemanticChanged = useCallback(() => setSemanticRevision((n) => n + 1), [])
  const onPromptFocused = useCallback(() => setFocusPrompt(false), [])

  const livePendingIds = new Set(
    Object.values(sessions)
      .map((s) => s?.state.pendingApprovalId)
      .filter((id): id is string => Boolean(id)),
  )
  const mergedPendingCount = new Set([
    ...livePendingIds,
    ...serverApprovals.filter((a) => !Object.values(sessions).some((s) => s?.state.items.some((i) => i.type === 'approval' && i.id === a.id && i.resolution))).map((a) => a.id),
  ]).size

  useEffect(() => {
    onPendingApprovals(projectId, mergedPendingCount)
  }, [mergedPendingCount, onPendingApprovals, projectId])

  const current = selected ? sessions[selected]?.state : undefined
  const decisionCount = Object.values(sessions).reduce((n, s) => n + (s?.state.decisions.length ?? 0), 0)
  const viewCount = current?.views.length ?? 0
  if (active && selected && destination === 'workspace' && (seenViews[selected] ?? 0) !== viewCount) {
    setSeenViews({ ...seenViews, [selected]: viewCount })
  }
  const unseenViews = selected ? Math.max(0, viewCount - (seenViews[selected] ?? 0)) : 0

  const handleOpenLearning = () => {
    open(
      'System Learning',
      <LearningDrawer
        key={projectId}
        projectId={projectId}
        onRun={startPlaybook}
        onProjectsChanged={onProjectsChanged}
      />,
    )
  }

  const hasSession = activeThreadId !== null || hydrated.state?.report != null || runs.length > 0
  const hasCachedHint = Boolean(
    initialCached && (initialCached.activeThreadId !== null || initialCached.reportVersion !== null),
  )
  const showAsk = !standaloneBoard && (newResearchMode || (hydrated.done && !hasSession))
  const showLoading =
    !standaloneBoard && !newResearchMode && !hydrated.done && !hasSession && !hasCachedHint
  const mountSplit = (hasSession || hasCachedHint) && !showAsk
  const splitVisible = destination === 'workspace' && !standaloneBoard && !showLoading

  return (
    <>
      {runs.map((run) => (
        <RunSubscription
          key={run.id}
          runId={run.id}
          projectId={projectId}
          onUpdate={onUpdate}
          onCompleted={onProjectsChanged}
        />
      ))}
      {active && (
        <>
          {destination === 'workspace' && standaloneBoard && (
            <InvestigationBoard
              projectId={projectId}
              mobile={mobile}
              webEnabled={webEnabled}
              documents={sources.documents}
              keyRevision={keyRevision}
              onBack={() => boardRequest && setBoardClosedForSeq(boardRequest.seq)}
              onSourcesChanged={onSourcesChanged}
            />
          )}

          {destination === 'workspace' && showLoading && (
            <main
              className="flex min-h-0 flex-1 items-center justify-center bg-canvas text-sm text-ink-muted"
              data-testid="workspace-loading"
            >
              Restoring workspace…
            </main>
          )}

          {destination === 'workspace' && showAsk && (
            <AskSurface
              projectId={projectId}
              datasets={sources.datasets}
              documents={sources.documents}
              webEnabled={webEnabled}
              refreshKey={`${sourceRevision}:${keyRevision}`}
              busy={thread.busy}
              prompt={thread.prompt}
              onPromptChange={thread.setPrompt}
              onAsk={thread.ask}
              onSourcesChanged={onSourcesChanged}
            />
          )}

          {/* Keep WorkspaceSplit mounted across Data/Actions tab switches to preserve scroll & state. */}
          {mountSplit && (
            <div
              className={
                splitVisible ? 'flex min-h-0 flex-1 flex-col overflow-hidden' : 'hidden'
              }
            >
              <WorkspaceSplit
                projectId={projectId}
                mobile={mobile}
                webEnabled={webEnabled}
                keyRevision={keyRevision}
                datasets={sources.datasets}
                documents={sources.documents}
                runs={runs}
                sessions={sessions}
                selectedRun={selected}
                onSelectRun={setSelected}
                onOntologyRunStarted={onOntologyRunStarted}
                onOpenExtensions={onOpenExtensions}
                thread={thread}
                focusPrompt={focusPrompt}
                onPromptFocused={onPromptFocused}
                onEndorsed={onSemanticChanged}
                onSourcesChanged={onSourcesChanged}
                onOpenActions={() => onNavigate('actions')}
                activeThreadId={activeThreadId}
                initialStageMode={hydrated.state?.stage_mode}
                initialReport={hydrated.state?.report ?? null}
                initialOntologyCount={hydrated.state?.ontology_node_count}
                onNewResearch={handleNewResearch}
              />
            </div>
          )}

          {destination === 'data' && (
            <DataHub
              projectId={projectId}
              datasets={sources.datasets}
              documents={sources.documents}
              sourceError={sourceError}
              onChanged={onSourcesChanged}
              semanticKey={semanticRevision + keyRevision}
              onSemanticChanged={onSemanticChanged}
              onOpenLearning={handleOpenLearning}
            />
          )}

          {destination === 'actions' && (
            <ActionHub
              projectId={projectId}
              sessions={sessions}
              decisionRefreshKey={decisionCount + keyRevision}
              onChanged={onSourcesChanged}
            />
          )}

          <MobileNav
            active={destination}
            badges={{
              actions: mergedPendingCount,
              workspace: destination === 'workspace' ? 0 : unseenViews,
            }}
            onSelect={onNavigate}
          />
        </>
      )}
    </>
  )
}
