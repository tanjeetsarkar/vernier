import { useState } from 'react'

import { api } from '../api/client'
import type { Thread } from '../api/types'
import { RunCard, type RunSummary } from './RunCard'

export interface RunEntry {
  id: string
  prompt: string
}

interface Props {
  runs: RunEntry[]
  selectedRun: string | null
  onSelect: (runId: string) => void
  onStarted: (run: RunEntry) => void
  onUpdate: (runId: string, summary: RunSummary) => void
}

const EXAMPLES = [
  'Why did Q3 revenue dip in the Northeast region, visualize the monthly trend, and recommend whether to shift supplier allocation?',
  'Which region had the highest revenue in 2024? Show a table.',
]

/** Ask questions; each question becomes a run with its own live activity timeline. */
export function ThreadChat({ runs, selectedRun, onSelect, onStarted, onUpdate }: Props) {
  const [thread, setThread] = useState<Thread | null>(null)
  const [prompt, setPrompt] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const ask = async (text: string) => {
    const question = text.trim()
    if (!question) return
    setBusy(true)
    setError(null)
    try {
      const current = thread ?? (await api.createThread(question.slice(0, 120)))
      setThread(current)
      const run = await api.startRun(current.id, question)
      onStarted({ id: run.id, prompt: question })
      setPrompt('')
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="flex h-full flex-col" data-testid="thread-chat">
      <div className="flex-1 space-y-4 overflow-y-auto pb-4">
        {!runs.length && (
          <div className="rounded-xl border border-dashed border-slate-300 p-6 text-sm text-slate-500">
            <p className="font-medium text-slate-700">Ask a business question.</p>
            <p className="mt-1">
              The app decides where to look — your datasets, ingested documents, or (if you allow it) the public
              web — and shows every step it takes, live.
            </p>
            <div className="mt-3 space-y-1">
              {EXAMPLES.map((example) => (
                <button key={example} type="button" className="block text-left text-sky-700 hover:underline" onClick={() => setPrompt(example)}>
                  → {example}
                </button>
              ))}
            </div>
          </div>
        )}
        {runs.map((run) => (
          <RunCard
            key={run.id}
            runId={run.id}
            prompt={run.prompt}
            selected={run.id === selectedRun}
            onSelect={() => onSelect(run.id)}
            onUpdate={onUpdate}
          />
        ))}
      </div>
      <form
        className="flex gap-2 border-t border-slate-200 pt-3"
        onSubmit={(e) => {
          e.preventDefault()
          void ask(prompt)
        }}
      >
        <textarea
          className="min-h-[3rem] flex-1 resize-y rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-400 focus:outline-none"
          placeholder="Ask about your data, documents, or the market…"
          value={prompt}
          data-testid="prompt-input"
          onChange={(e) => setPrompt(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              void ask(prompt)
            }
          }}
        />
        <button className="rounded-lg bg-sky-600 px-4 text-sm font-medium text-white hover:bg-sky-700 disabled:opacity-50" disabled={busy || !prompt.trim()}>
          Ask
        </button>
      </form>
      {error && <p className="mt-1 text-sm text-rose-600">{error}</p>}
    </section>
  )
}
