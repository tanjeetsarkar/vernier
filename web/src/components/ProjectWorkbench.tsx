import { useCallback, useEffect, useRef, useState } from 'react'

import { api } from '../api/client'
import type { Playbook } from '../api/learningTypes'
import type { OntologyExpandResponse } from '../api/reportTypes'
import type { ApprovalRequest, Dataset, DocumentSummary } from '../api/types'
import { useSheet } from '../lib/sheet'
import { useProjectThread, type RunEntry } from '../lib/useProjectThread'
import { useRun, type RunSession } from '../lib/useRun'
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
      setRuns((prev) => [...prev, run])
      setSelected(run.id)
      if (boardRequest) setBoardClosedForSeq(boardRequest.seq)
      onNavigate('workspace')
      onProjectsChanged()
    },
    [boardRequest, onNavigate, onProjectsChanged],
  )
  const thread = useProjectThread(projectId, onStarted)
  const { runPlaybook } = thread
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
      const entry: RunEntry = {
        id: res.run_id,
        prompt: `Research deeper on "${res.label}"`,
      }
      setRuns((prev) => (prev.some((r) => r.id === entry.id) ? prev : [...prev, entry]))
      setSelected(entry.id)
      onNavigate('workspace')
      onProjectsChanged()
    },
    [onNavigate, onProjectsChanged],
  )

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
          {destination === 'workspace' &&
            (standaloneBoard ? (
              <InvestigationBoard
                projectId={projectId}
                mobile={mobile}
                webEnabled={webEnabled}
                documents={sources.documents}
                keyRevision={keyRevision}
                onBack={() => boardRequest && setBoardClosedForSeq(boardRequest.seq)}
                onSourcesChanged={onSourcesChanged}
              />
            ) : runs.length === 0 ? (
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
            ) : (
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
              />
            ))}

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
