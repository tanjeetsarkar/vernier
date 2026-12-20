import { useCallback, useEffect, useRef, useState } from 'react'

import { api } from '../api/client'
import type { Playbook } from '../api/learningTypes'
import type { Dataset, DocumentSummary } from '../api/types'
import { useSheet } from '../lib/sheet'
import { useProjectThread, type RunEntry } from '../lib/useProjectThread'
import { useRun, type RunSession } from '../lib/useRun'
import { DecisionsLog } from './DecisionsLog'
import { InvestigationBoard } from './investigation/InvestigationBoard'
import { LearningDrawer } from './LearningDrawer'
import { MobileNav, type MobilePane } from './MobileNav'
import { SourcesPanel } from './SourcesPanel'
import { ThreadChat } from './ThreadChat'
import { ViewCanvas } from './ViewCanvas'

interface Props {
  projectId: string
  active: boolean
  mobile: boolean
  keyRevision: number
  webEnabled: boolean
  onProjectsChanged: () => void
  learningRequest: { projectId: string } | null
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

/** Visited projects keep their thread and stream subscriptions mounted, but only the active UI renders. */
export function ProjectWorkbench({ projectId, active, mobile, keyRevision, webEnabled, onProjectsChanged, learningRequest }: Props) {
  const [sources, setSources] = useState<{ datasets: Dataset[]; documents: DocumentSummary[] }>({ datasets: [], documents: [] })
  const [sourceError, setSourceError] = useState<string | null>(null)
  const [sourceRevision, setSourceRevision] = useState(0)
  const [semanticRevision, setSemanticRevision] = useState(0)
  const [runs, setRuns] = useState<RunEntry[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [sessions, setSessions] = useState<Record<string, RunSession | undefined>>({})
  const [tab, setTab] = useState<'views' | 'decisions'>('views')
  const [pane, setPane] = useState<'sources' | 'research' | 'results'>('research')
  const [seenViews, setSeenViews] = useState<Record<string, number>>({})
  const [focusPrompt, setFocusPrompt] = useState(false)
  const [board, setBoard] = useState(false)
  const { open } = useSheet()
  const handledLearning = useRef<typeof learningRequest>(null)

  useEffect(() => {
    if (!active) return
    let live = true
    Promise.all([api.datasets(projectId), api.documents(projectId)]).then(
      ([datasets, documents]) => {
        if (!live) return
        setSources({ datasets, documents })
        setSourceError(null)
      },
      (e: unknown) => { if (live) setSourceError(String(e)) },
    )
    return () => { live = false }
  }, [active, projectId, keyRevision, sourceRevision])

  const onStarted = useCallback((run: RunEntry) => {
    setRuns((prev) => [...prev, run])
    setSelected(run.id)
    setTab('views')
    onProjectsChanged()
  }, [onProjectsChanged])
  const thread = useProjectThread(projectId, onStarted)
  const { runPlaybook } = thread
  const startPlaybook = useCallback(async (playbook: Playbook) => {
    await runPlaybook(playbook)
    setBoard(false)
    setPane('research')
  }, [runPlaybook])
  useEffect(() => {
    if (!active || !learningRequest || learningRequest === handledLearning.current) return
    handledLearning.current = learningRequest
    open('System Learning', <LearningDrawer key={projectId} projectId={projectId} onRun={startPlaybook} onProjectsChanged={onProjectsChanged} />)
  }, [active, learningRequest, open, onProjectsChanged, projectId, startPlaybook])
  const onUpdate = useCallback((runId: string, session: RunSession) => {
    setSessions((prev) => ({ ...prev, [runId]: session }))
  }, [])
  const onSemanticChanged = () => setSemanticRevision((n) => n + 1)

  const current = selected ? sessions[selected]?.state : undefined
  const decisionCount = Object.values(sessions).reduce((n, s) => n + (s?.state.decisions.length ?? 0), 0)
  const pendingApprovals = Object.values(sessions).filter((s) => s?.state.pendingApprovalId).length
  const activePane: MobilePane = board ? 'board' : pane === 'results' ? (tab === 'views' ? 'canvas' : 'decisions') : pane
  const viewCount = current?.views.length ?? 0
  const onCanvas = !board && (!mobile || activePane === 'canvas')
  if (active && selected && onCanvas && (seenViews[selected] ?? 0) !== viewCount) {
    setSeenViews({ ...seenViews, [selected]: viewCount })
  }
  const unseenViews = selected ? Math.max(0, viewCount - (seenViews[selected] ?? 0)) : 0
  const showPane = (id: MobilePane) => {
    setBoard(id === 'board')
    if (id === 'board') return
    if (id === 'canvas' || id === 'decisions') {
      setTab(id === 'canvas' ? 'views' : 'decisions')
      setPane('results')
    } else setPane(id)
  }
  const hidden = (p: typeof pane) => (pane === p ? '' : 'max-md:hidden')
  const onAsk = (text: string) => {
    thread.setPrompt(text)
    setFocusPrompt(true)
    setPane('research')
  }
  const onPromptFocused = useCallback(() => setFocusPrompt(false), [])

  return (
    <>
      {runs.map((run) => (
        <RunSubscription key={run.id} runId={run.id} projectId={projectId} onUpdate={onUpdate} onCompleted={onProjectsChanged} />
      ))}
      {active && (
        <>
          {board ? (
            <InvestigationBoard projectId={projectId} mobile={mobile} webEnabled={webEnabled}
              documents={sources.documents} keyRevision={keyRevision} onBack={() => setBoard(false)}
              onSourcesChanged={() => { setSourceRevision((n) => n + 1); onProjectsChanged() }} />
          ) : <main className="grid min-h-0 flex-1 grid-cols-1 gap-4 p-4 max-md:grid-rows-[minmax(0,1fr)] max-md:p-3 max-md:pb-[calc(4.5rem+env(safe-area-inset-bottom))] lg:grid-cols-[260px_minmax(0,1fr)_minmax(0,1fr)]">
            <aside className={`min-h-0 overflow-y-auto ${hidden('sources')}`} data-testid="pane-sources">
              {sourceError && <p role="alert" className="mb-2 text-xs text-rose-600">{sourceError}</p>}
              <SourcesPanel
                projectId={projectId}
                {...sources}
                onChanged={() => {
                  setSourceRevision((n) => n + 1)
                  onProjectsChanged()
                }}
                semanticKey={semanticRevision + keyRevision}
                onSemanticChanged={onSemanticChanged}
              />
            </aside>
            <div className={`min-h-0 ${hidden('research')}`} data-testid="pane-research">
              <ThreadChat
                projectId={projectId}
                runs={runs}
                sessions={sessions}
                sourcesKey={`${sourceRevision}:${keyRevision}`}
                thread={thread}
                selectedRun={selected}
                onSelect={setSelected}
                onEndorsed={onSemanticChanged}
                focusPrompt={focusPrompt}
                onPromptFocused={onPromptFocused}
              />
            </div>
            <aside className={`min-h-0 min-w-0 overflow-y-auto ${hidden('results')}`} data-testid="pane-results">
              <nav className="mb-3 flex gap-4 max-md:hidden border-b border-slate-200 text-sm">
                {(['views', 'decisions'] as const).map((t) => (
                  <button
                    key={t}
                    type="button"
                    className={`-mb-px border-b-2 pb-1 capitalize ${tab === t ? 'border-sky-600 font-medium text-sky-700' : 'border-transparent text-slate-500'}`}
                    onClick={() => setTab(t)}
                  >
                    {t}
                  </button>
                ))}
                <button type="button" data-testid="open-board" className="pb-1 text-slate-500 hover:text-sky-700" onClick={() => setBoard(true)}>Board</button>
              </nav>
              {tab === 'views' ? (
                <ViewCanvas views={current?.views ?? []} citations={current?.citations} onAsk={onAsk} />
              ) : (
                <DecisionsLog projectId={projectId} refreshKey={decisionCount + keyRevision} />
              )}
            </aside>
          </main>}
          <MobileNav
            active={activePane}
            badges={{ research: pendingApprovals, canvas: activePane === 'canvas' ? 0 : unseenViews }}
            onSelect={showPane}
          />
        </>
      )}
    </>
  )
}
