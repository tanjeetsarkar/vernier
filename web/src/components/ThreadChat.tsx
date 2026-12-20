import { useEffect, useRef } from 'react'

import type { RunEntry, useProjectThread } from '../lib/useProjectThread'
import type { RunSession } from '../lib/useRun'
import { EmptyThreadHome } from './EmptyThreadHome'
import { RunCard } from './RunCard'

interface Props {
  projectId: string
  runs: RunEntry[]
  sessions: Record<string, RunSession | undefined>
  /** Changes when sources change, so the empty-thread digest refreshes. */
  sourcesKey: string
  thread: ReturnType<typeof useProjectThread>
  selectedRun: string | null
  onSelect: (runId: string) => void
  onEndorsed: () => void
  focusPrompt: boolean
  onPromptFocused: () => void
}

/** Ask questions; each question becomes a run with its own live activity timeline. */
export function ThreadChat({
  projectId, runs, sessions, sourcesKey, thread, selectedRun, onSelect, onEndorsed, focusPrompt, onPromptFocused,
}: Props) {
  const { prompt, setPrompt, busy, error, ask } = thread
  const input = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    if (!focusPrompt) return
    input.current?.focus()
    onPromptFocused()
  }, [focusPrompt, onPromptFocused])

  return (
    <section className="flex h-full flex-col" data-testid="thread-chat">
      <div className="flex-1 space-y-4 overflow-y-auto pb-4">
        {!runs.length && <EmptyThreadHome projectId={projectId} refreshKey={sourcesKey} busy={busy} onAsk={(text) => void ask(text)} />}
        {runs.map((run) => {
          const session = sessions[run.id]
          return session && (
            <RunCard
              key={run.id}
              projectId={projectId}
              runId={run.id}
              prompt={run.prompt}
              selected={run.id === selectedRun}
              session={session}
              onSelect={() => onSelect(run.id)}
              onEndorsed={onEndorsed}
            />
          )
        })}
      </div>
      <form
        className="flex gap-2 border-t border-slate-200 pt-3"
        onSubmit={(e) => {
          e.preventDefault()
          void ask(prompt)
        }}
      >
        <textarea
          ref={input}
          className="min-h-[3rem] min-w-0 flex-1 resize-y rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-400 focus:outline-none"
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
