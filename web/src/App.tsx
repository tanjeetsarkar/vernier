import { useCallback, useEffect, useState } from 'react'

import { api } from './api/client'
import type { Dataset, DocumentSummary, WorkspaceStatus } from './api/types'
import { DecisionsLog } from './components/DecisionsLog'
import { MobileNav, type MobilePane } from './components/MobileNav'
import type { RunSummary } from './components/RunCard'
import { SourcesPanel } from './components/SourcesPanel'
import { ThreadChat, type RunEntry } from './components/ThreadChat'
import { ViewCanvas } from './components/ViewCanvas'
import { WorkspaceBar } from './components/WorkspaceBar'
import { useIsMobile } from './lib/useMediaQuery'

/**
 * Three-pane workbench: sources (left), live investigation (center), views & decisions (right).
 * Below 768px the panes stay mounted (live streams keep running) but only the one picked in the
 * bottom tab bar is shown.
 */
export default function App() {
  const [status, setStatus] = useState<WorkspaceStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [datasets, setDatasets] = useState<Dataset[]>([])
  const [documents, setDocuments] = useState<DocumentSummary[]>([])
  const [runs, setRuns] = useState<RunEntry[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [summaries, setSummaries] = useState<Record<string, RunSummary>>({})
  const [tab, setTab] = useState<'views' | 'decisions'>('views')
  const [pane, setPane] = useState<'sources' | 'research' | 'results'>('research')
  const [seenViews, setSeenViews] = useState<Record<string, number>>({})
  const [draft, setDraft] = useState<{ text: string; nonce: number } | undefined>()
  const mobile = useIsMobile()

  const refresh = useCallback(
    () =>
      Promise.all([api.workspace(), api.datasets(), api.documents()]).then(
        ([ws, ds, docs]) => {
          setStatus(ws)
          setDatasets(ds)
          setDocuments(docs)
          setError(null)
        },
        (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
      ),
    [],
  )

  useEffect(() => {
    void refresh()
  }, [refresh])

  const onUpdate = useCallback((runId: string, summary: RunSummary) => {
    setSummaries((prev) => ({ ...prev, [runId]: summary }))
  }, [])

  const current = selected ? summaries[selected] : undefined
  const decisionCount = Object.values(summaries).reduce((n, s) => n + s.decisions, 0)
  const pendingApprovals = Object.values(summaries).filter((s) => s.pendingApproval).length
  const active: MobilePane = pane === 'results' ? (tab === 'views' ? 'canvas' : 'decisions') : pane
  const viewCount = current?.views.length ?? 0
  const onCanvas = !mobile || active === 'canvas'
  if (selected && onCanvas && (seenViews[selected] ?? 0) !== viewCount) {
    setSeenViews({ ...seenViews, [selected]: viewCount })
  }
  const unseenViews = selected ? Math.max(0, viewCount - (seenViews[selected] ?? 0)) : 0
  const showPane = (id: MobilePane) => {
    if (id === 'canvas' || id === 'decisions') {
      setTab(id === 'canvas' ? 'views' : 'decisions')
      setPane('results')
    } else setPane(id)
  }
  const hidden = (p: typeof pane) => (pane === p ? '' : 'max-md:hidden')
  const onAsk = useCallback((text: string) => {
    setDraft((prev) => ({ text, nonce: (prev?.nonce ?? 0) + 1 }))
    setPane('research')
  }, [])

  return (
    <div className="flex h-full flex-col">
      <WorkspaceBar
        status={status}
        error={error}
        onToggleWeb={(enabled) => {
          api.setWebSearch(enabled).then(setStatus, (e: unknown) => setError(String(e)))
        }}
        onKeySaved={() => void refresh()}
      />
      <main className="grid min-h-0 flex-1 grid-cols-1 gap-4 p-4 max-md:grid-rows-[minmax(0,1fr)] max-md:p-3 max-md:pb-[calc(4.5rem+env(safe-area-inset-bottom))] lg:grid-cols-[260px_minmax(0,1fr)_minmax(0,1fr)]">
        <aside className={`min-h-0 overflow-y-auto ${hidden('sources')}`} data-testid="pane-sources">
          <SourcesPanel datasets={datasets} documents={documents} onChanged={() => void refresh()} />
        </aside>
        <div className={`min-h-0 ${hidden('research')}`} data-testid="pane-research">
          <ThreadChat
            runs={runs}
            sourcesKey={`${datasets.length}:${documents.length}`}
            selectedRun={selected}
            onSelect={setSelected}
            onStarted={(run) => {
              setRuns((prev) => [...prev, run])
              setSelected(run.id)
              setTab('views')
            }}
            onUpdate={onUpdate}
            draft={draft}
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
          </nav>
          {tab === 'views' ? (
            <ViewCanvas views={current?.views ?? []} citations={current?.citations} onAsk={onAsk} />
          ) : (
            <DecisionsLog refreshKey={decisionCount} />
          )}
        </aside>
      </main>
      <MobileNav
        active={active}
        badges={{ research: pendingApprovals, canvas: active === 'canvas' ? 0 : unseenViews }}
        onSelect={showPane}
      />
    </div>
  )
}
