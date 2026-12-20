import { useCallback, useEffect, useState } from 'react'

import { api } from './api/client'
import type { Dataset, DocumentSummary, WorkspaceStatus } from './api/types'
import { DecisionsLog } from './components/DecisionsLog'
import type { RunSummary } from './components/RunCard'
import { SourcesPanel } from './components/SourcesPanel'
import { ThreadChat, type RunEntry } from './components/ThreadChat'
import { ViewCanvas } from './components/ViewCanvas'
import { WorkspaceBar } from './components/WorkspaceBar'

/** Three-pane workbench: sources (left), live investigation (center), views & decisions (right). */
export default function App() {
  const [status, setStatus] = useState<WorkspaceStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [datasets, setDatasets] = useState<Dataset[]>([])
  const [documents, setDocuments] = useState<DocumentSummary[]>([])
  const [runs, setRuns] = useState<RunEntry[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [summaries, setSummaries] = useState<Record<string, RunSummary>>({})
  const [tab, setTab] = useState<'views' | 'decisions'>('views')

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
      <main className="grid min-h-0 flex-1 grid-cols-1 gap-4 p-4 lg:grid-cols-[260px_minmax(0,1fr)_minmax(0,1fr)]">
        <aside className="min-h-0 overflow-y-auto">
          <SourcesPanel datasets={datasets} documents={documents} onChanged={() => void refresh()} />
        </aside>
        <div className="min-h-0">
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
          />
        </div>
        <aside className="min-h-0 overflow-y-auto">
          <nav className="mb-3 flex gap-4 border-b border-slate-200 text-sm">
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
            <ViewCanvas views={current?.views ?? []} citations={current?.citations} />
          ) : (
            <DecisionsLog refreshKey={decisionCount} />
          )}
        </aside>
      </main>
    </div>
  )
}
