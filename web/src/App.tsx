import { useCallback, useEffect, useRef, useState } from 'react'

import { api } from './api/client'
import type { Playbook } from './api/learningTypes'
import type { OntologyExpandResponse, ProjectSessionState } from './api/reportTypes'
import type { ApprovalRequest, AuthMe, BudgetStatus, Dataset, DocumentSummary, WorkspaceStatus } from './api/types'
import { ActionHub } from './components/ActionHub'
import { AskSurface } from './components/AskSurface'
import { DataHub } from './components/DataHub'
import { ExtensionsCatalog } from './components/ExtensionsCatalog'
import { LearningDrawer } from './components/LearningDrawer'
import { MobileNav } from './components/MobileNav'
import { SettingsWorkspace, type SettingsSectionId } from './components/settings/SettingsWorkspace'
import { WorkspaceBar, type Destination } from './components/WorkspaceBar'
import { WorkspaceSplit } from './components/WorkspaceSplit'
import { useSheet } from './lib/sheet'
import { useIsMobile } from './lib/useMediaQuery'
import { useProjects } from './lib/useProjects'
import { useProjectThread, type RunEntry } from './lib/useProjectThread'
import { useRun, type RunSession } from './lib/useRun'
import { useTheme } from './lib/useTheme'
import { getCachedWorkspace, saveCachedWorkspace } from './lib/workspaceSession'

interface SubscriptionProps {
  runId: string
  projectId: string
  onUpdate: (runId: string, session: RunSession) => void
  onCompleted: () => void
  onTerminal?: () => void
}

function RunSubscription({ runId, projectId, onUpdate, onCompleted, onTerminal }: SubscriptionProps) {
  const { state, decide, cancel } = useRun(runId, projectId)
  useEffect(() => onUpdate(runId, { state, decide, cancel }), [runId, state, decide, cancel, onUpdate])
  useEffect(() => {
    if (state.status === 'completed') onCompleted()
    if (
      state.status === 'completed' ||
      state.status === 'failed' ||
      state.status === 'cancelled'
    ) {
      onTerminal?.()
    }
  }, [state.status, onCompleted, onTerminal])
  return null
}

interface SessionProps {
  projectId: string
  active: boolean
  mobile: boolean
  destination: Destination
  onNavigate: (destination: Destination) => void
  onPendingApprovals: (projectId: string, count: number) => void
  keyRevision: number
  webEnabled: boolean
  onProjectsChanged: () => void
  onRunTerminal: () => void
  extensionsRequest: { projectId: string; seq: number } | null
  onOpenExtensions: () => void
  principal: AuthMe | null
  workspaceStatus?: WorkspaceStatus | null
  onStarterLaunched?: (projectId: string) => void
  onOpenSettings?: () => void
}

/** Visited projects keep their thread, hydrated session state, and SSE subscriptions mounted. */
function ProjectSession({
  projectId,
  active,
  mobile,
  destination,
  onNavigate,
  onPendingApprovals,
  keyRevision,
  webEnabled,
  onProjectsChanged,
  onRunTerminal,
  extensionsRequest,
  onOpenExtensions,
  principal,
  workspaceStatus = null,
  onStarterLaunched,
  onOpenSettings,
}: SessionProps) {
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
  const handledExtensions = useRef<typeof extensionsRequest>(null)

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
      onNavigate('workspace')
      onProjectsChanged()
    },
    [onNavigate, onProjectsChanged, projectId],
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
    if (!active || !extensionsRequest || extensionsRequest === handledExtensions.current) return
    handledExtensions.current = extensionsRequest
    open(
      'Playbooks & Packs',
      <ExtensionsCatalog principal={principal} projectId={projectId} />,
    )
  }, [active, extensionsRequest, open, principal, projectId])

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
    ...serverApprovals
      .filter((a) => !Object.values(sessions).some((s) => s?.state.items.some((i) => i.type === 'approval' && i.id === a.id && i.resolution)))
      .map((a) => a.id),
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
        principal={principal}
        onRun={startPlaybook}
        onProjectsChanged={onProjectsChanged}
      />,
    )
  }

  const hasSession = activeThreadId !== null || hydrated.state?.report != null || runs.length > 0
  const hasCachedHint = Boolean(
    initialCached && (initialCached.activeThreadId !== null || initialCached.reportVersion !== null),
  )
  const showAsk = newResearchMode || (hydrated.done && !hasSession)
  const showLoading = !newResearchMode && !hydrated.done && !hasSession && !hasCachedHint
  const mountSplit = (hasSession || hasCachedHint) && !showAsk
  const splitVisible = destination === 'workspace' && !showLoading

  return (
    <>
      {runs.map((run) => (
        <RunSubscription
          key={run.id}
          runId={run.id}
          projectId={projectId}
          onUpdate={onUpdate}
          onCompleted={onProjectsChanged}
          onTerminal={onRunTerminal}
        />
      ))}
      {active && (
        <>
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
              modelId={thread.modelId}
              onModelIdChange={thread.setModelId}
              onAsk={thread.ask}
              onSourcesChanged={onSourcesChanged}
              error={thread.error}
              errorStatus={thread.errorStatus}
              workspaceStatus={workspaceStatus}
              principal={principal}
              onStarterLaunched={onStarterLaunched}
              onOpenSettings={onOpenSettings}
            />
          )}

          {/* Keep WorkspaceSplit mounted across Data/Actions tab switches to preserve scroll & state. */}
          {mountSplit && (
            <div className={splitVisible ? 'flex min-h-0 flex-1 flex-col overflow-hidden' : 'hidden'}>
              <WorkspaceSplit
                projectId={projectId}
                mobile={mobile}
                keyRevision={keyRevision}
                datasets={sources.datasets}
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

export default function App() {
  const [status, setStatus] = useState<WorkspaceStatus | null>(null)
  const [principal, setPrincipal] = useState<AuthMe | null>(null)
  const [budget, setBudget] = useState<BudgetStatus | null>(null)
  const [workspaceError, setWorkspaceError] = useState<string | null>(null)
  const [webBusy, setWebBusy] = useState(false)
  const [keyRevision, setKeyRevision] = useState(0)
  const [budgetRevision, setBudgetRevision] = useState(0)
  const [destination, setDestination] = useState<Destination>('workspace')
  const [settingsSection, setSettingsSection] = useState<SettingsSectionId>('preferences')
  const [settingsKey, setSettingsKey] = useState(0)
  const [pendingByProject, setPendingByProject] = useState<Record<string, number>>({})
  const [extensionsRequest, setExtensionsRequest] = useState<{ projectId: string; seq: number } | null>(null)
  const workspaceRequest = useRef(0)
  const projects = useProjects()
  const mobile = useIsMobile()
  const { close } = useSheet()
  const { theme, setTheme, toggleTheme } = useTheme()

  const loadWorkspace = useCallback((work: () => Promise<WorkspaceStatus>) => {
    const version = ++workspaceRequest.current
    return work().then(
      (result) => {
        if (version !== workspaceRequest.current) return
        setStatus(result)
        setWorkspaceError(null)
      },
      (e: unknown) => {
        if (version === workspaceRequest.current) setWorkspaceError(String(e))
      },
    )
  }, [])

  const loadAuth = useCallback((projectId?: string) => {
    return api.authMe(projectId).then(
      (me) => setPrincipal(me),
      () => setPrincipal(null),
    )
  }, [])

  useEffect(() => {
    void loadWorkspace(api.workspace)
    void loadAuth(projects.id)
  }, [loadAuth, loadWorkspace, projects.id])

  useEffect(() => {
    let live = true
    api.projectUsage(projects.id).then(
      (b) => {
        if (live) setBudget(b)
      },
      () => {
        if (live) setBudget(null)
      },
    )
    return () => {
      live = false
    }
  }, [projects.id, keyRevision, budgetRevision, destination])

  const onRunTerminal = useCallback(() => setBudgetRevision((n) => n + 1), [])

  useEffect(close, [close, projects.id])

  const onPendingApprovals = useCallback((projectId: string, count: number) => {
    setPendingByProject((prev) => (prev[projectId] === count ? prev : { ...prev, [projectId]: count }))
  }, [])

  return (
    <div className="flex h-full flex-col bg-canvas text-ink">
      <WorkspaceBar
        status={status}
        error={workspaceError}
        webBusy={webBusy}
        onToggleWeb={(enabled) => {
          setWebBusy(true)
          void loadWorkspace(() => api.setWebSearch(enabled)).finally(() => setWebBusy(false))
        }}
        onKeySaved={() => {
          void loadWorkspace(api.workspace)
          void loadAuth(projects.id)
          void projects.refresh()
          setKeyRevision((n) => n + 1)
        }}
        projects={projects.projects}
        projectId={projects.id}
        creatingProject={projects.creating}
        savingProject={projects.saving}
        projectError={projects.error}
        onSelectProject={projects.select}
        onCreateProject={projects.create}
        onPatchProject={projects.patch}
        onOpenExtensions={() =>
          setExtensionsRequest((prev) => ({ projectId: projects.id, seq: (prev?.seq ?? 0) + 1 }))
        }
        onOpenSettings={() => {
          setSettingsSection('preferences')
          setSettingsKey((n) => n + 1)
          setDestination('settings')
        }}
        onOpenAdmin={() => {
          setSettingsSection('usage')
          setSettingsKey((n) => n + 1)
          setDestination('settings')
        }}
        principal={principal}
        budget={budget}
        destination={destination}
        onNavigate={setDestination}
        pendingApprovals={pendingByProject[projects.id] ?? 0}
        theme={theme}
        onToggleTheme={toggleTheme}
      />
      {destination === 'settings' && (
        <SettingsWorkspace
          key={settingsKey}
          principal={principal}
          projectId={projects.id}
          theme={theme}
          onToggleTheme={toggleTheme}
          onSetTheme={setTheme}
          initialSection={settingsSection}
        />
      )}
      {projects.visited.map((id) => (
        <ProjectSession
          key={id}
          projectId={id}
          active={id === projects.id}
          mobile={mobile}
          destination={destination}
          onNavigate={setDestination}
          onPendingApprovals={onPendingApprovals}
          keyRevision={keyRevision}
          webEnabled={status?.settings.web_search_enabled ?? false}
          onProjectsChanged={projects.refresh}
          onRunTerminal={onRunTerminal}
          extensionsRequest={extensionsRequest?.projectId === id ? extensionsRequest : null}
          onOpenExtensions={() =>
            setExtensionsRequest((prev) => ({ projectId: projects.id, seq: (prev?.seq ?? 0) + 1 }))
          }
          principal={principal}
          workspaceStatus={status}
          onStarterLaunched={(newPid) => {
            void projects.refresh()
            projects.select(newPid)
            setDestination('workspace')
          }}
          onOpenSettings={() => {
            setSettingsSection('providers')
            setSettingsKey((n) => n + 1)
            setDestination('settings')
          }}
        />
      ))}
    </div>
  )
}
