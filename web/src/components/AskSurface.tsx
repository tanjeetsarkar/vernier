import { useEffect, useRef, useState, type DragEvent } from 'react'

import { api } from '../api/client'
import type { AuthMe, Dataset, DocumentSummary, KpiItem, StarterQuestion, StarterState, WorkspaceStatus } from '../api/types'
import { VernierLogo } from './VernierLogo'
import { ModelSelectorPill } from './ModelSelectorPill'
import { PlaybookSlashPicker } from './PlaybookSlashPicker'
import { StarterPackGallery } from './StarterPackGallery'
import { KpiStripView } from './views/KpiStripView'

const DATA_EXT_RE = /\.(csv|tsv|parquet|json|jsonl|ndjson|xml|rss|atom)$/i
const DOC_EXT_RE = /\.(pdf|docx|pptx)$/i
const SINGLE_URL_RE = /^https?:\/\/\S+$/i

const EMPTY_EXAMPLES: { label: string; prompt: string }[] = [
  { label: 'Compare cloud GPU pricing', prompt: 'Compare current cloud GPU hourly pricing across major providers and visualize the differences.' },
  { label: 'Analyze a dataset', prompt: 'Summarize the key trends, outliers, and monthly performance in my uploaded data.' },
  { label: 'Research a market shift', prompt: 'What recent developments are shaping this market, and what decision should we consider?' },
]

interface Props {
  projectId: string
  datasets: Dataset[]
  documents: DocumentSummary[]
  webEnabled: boolean
  refreshKey: string
  busy: boolean
  prompt: string
  onPromptChange: (value: string) => void
  modelId?: string
  onModelIdChange?: (value: string) => void
  onAsk: (prompt: string) => Promise<void>
  onSourcesChanged: () => void
  error?: string | null
  errorStatus?: number | null
  workspaceStatus?: WorkspaceStatus | null
  principal?: AuthMe | null
  onStarterLaunched?: (projectId: string) => void
  onOpenSettings?: () => void
}

function looksLikeFeed(url: string): boolean {
  return /\.(xml|rss|atom)(\?|$)|\/(feed|rss|atom)(\/|\?|$)/i.test(url)
}

/**
 * State A (Idle / New Thread) inside Workspace:
 * Single calm omnibox accepting questions, pasted URLs/RSS, or drag-and-drop files with
 * inline ingestion progress and at most 3 starter chips below.
 */
export function AskSurface({
  projectId,
  datasets,
  documents,
  webEnabled,
  refreshKey,
  busy,
  prompt,
  onPromptChange,
  modelId = '',
  onModelIdChange,
  onAsk,
  onSourcesChanged,
  error = null,
  errorStatus = null,
  workspaceStatus = null,
  principal = null,
  onStarterLaunched,
  onOpenSettings,
}: Props) {
  const [starters, setStarters] = useState<StarterState | null>(null)
  const [dragging, setDragging] = useState(false)
  const [ingesting, setIngesting] = useState<string | null>(null)
  const [ingestStatus, setIngestStatus] = useState<{ ok: boolean; text: string } | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    let live = true
    api.starterState(projectId).then(
      (s) => {
        if (live) setStarters(s)
      },
      () => {
        // non-fatal on idle screen
      },
    )
    return () => {
      live = false
    }
  }, [projectId, refreshKey])

  const ingestFile = async (file: File) => {
    const isDoc = DOC_EXT_RE.test(file.name)
    if (!isDoc && !DATA_EXT_RE.test(file.name)) {
      setIngestStatus({ ok: false, text: `Unsupported file type: ${file.name}` })
      return
    }
    setIngesting(`Ingesting ${file.name}…`)
    setIngestStatus(null)
    try {
      const plugin = isDoc
        ? 'docling_parser'
        : /\.(xml|rss|atom)$/i.test(file.name)
          ? 'rss_news'
          : 'local_dataset'
      const res = await api.upload(file, plugin, projectId)
      const summary = res.datasets.length
        ? `Validated ${res.datasets[0].row_count.toLocaleString()} rows from ${file.name}`
        : res.documents.length
          ? `Indexed ${res.documents.length} document(s) from ${file.name}`
          : res.skipped_duplicates
            ? `${file.name} already in project (${res.skipped_duplicates} duplicate skipped)`
            : `Processed ${file.name}`
      setIngestStatus({ ok: true, text: summary })
      onSourcesChanged()
    } catch (e) {
      setIngestStatus({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally {
      setIngesting(null)
    }
  }

  const handleDrop = (e: DragEvent) => {
    e.preventDefault()
    setDragging(false)
    const files = Array.from(e.dataTransfer.files)
    if (files.length) void ingestFile(files[0])
  }

  const submit = async () => {
    const trimmed = prompt.trim()
    if (!trimmed || busy || ingesting) return
    if (SINGLE_URL_RE.test(trimmed)) {
      const plugin = looksLikeFeed(trimmed) ? 'rss_news' : 'web_url'
      setIngesting(`Fetching ${trimmed}…`)
      setIngestStatus(null)
      try {
        const res = await api.ingest(plugin, { url: trimmed }, projectId)
        setIngestStatus({
          ok: true,
          text: res.documents.length
            ? `Indexed ${res.documents.length} document(s)`
            : 'Source already indexed',
        })
        onSourcesChanged()
        onPromptChange('')
        await onAsk(`Summarize and visualize the key findings from ${trimmed}`)
      } catch (e) {
        setIngestStatus({ ok: false, text: e instanceof Error ? e.message : String(e) })
      } finally {
        setIngesting(null)
      }
      return
    }
    await onAsk(trimmed)
  }

  const totalSources = datasets.length + documents.length
  const contextParts: string[] = []
  if (totalSources > 0) {
    contextParts.push(`Using ${totalSources} project source${totalSources === 1 ? '' : 's'}`)
  }
  contextParts.push(webEnabled ? 'Web search ready' : 'Local project only')

  const lead = starters?.digests[0] ?? null
  const leadKpis =
    lead?.headline_view?.kind === 'kpi_strip' ? (lead.headline_view.spec.items as KpiItem[]) : null
  const chips: Pick<StarterQuestion, 'label' | 'prompt'>[] =
    starters && starters.starter_questions.length > 0
      ? starters.starter_questions.slice(0, 3)
      : EMPTY_EXAMPLES

  return (
    <section
      className="flex min-h-0 flex-1 flex-col items-center justify-center overflow-y-auto px-4 py-10 max-md:justify-start max-md:py-8 max-md:pb-[calc(5.5rem+env(safe-area-inset-bottom))]"
      data-testid="ask-surface"
    >
      <div className="w-full max-w-2xl space-y-6">
        <div className="flex flex-col items-center gap-3 text-center">
          <VernierLogo size={36} showWordmark={false} />
          <h1 className="text-2xl font-semibold tracking-tight text-ink sm:text-3xl">
            What do you want to make sense of?
          </h1>
        </div>

        {/* Unified Omnibox — zero dropdowns or settings visible by default */}
        <form
          data-testid="ask-omnibox"
          onDragOver={(e) => {
            e.preventDefault()
            setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={handleDrop}
          onSubmit={(e) => {
            e.preventDefault()
            void submit()
          }}
          className={`relative rounded-[var(--radius-card)] border bg-surface p-3 shadow-xs transition-colors ${
            dragging ? 'border-brand ring-2 ring-brand-soft' : 'border-border-strong focus-within:border-brand focus-within:ring-2 focus-within:ring-brand-soft/60'
          }`}
        >
          <PlaybookSlashPicker
            projectId={projectId}
            query={prompt}
            onSelect={(insert) => {
              onPromptChange(insert)
              inputRef.current?.focus()
            }}
          />
          <textarea
            ref={inputRef}
            rows={3}
            data-testid="prompt-input"
            value={prompt}
            onChange={(e) => onPromptChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                void submit()
              }
            }}
            placeholder="Ask a question, paste a URL or RSS link, or drop CSV, Parquet, JSON, PDF, or DOCX…"
            className="w-full resize-none bg-transparent text-sm leading-relaxed text-ink placeholder:text-ink-subtle focus:outline-none"
          />

          <div className="mt-2 flex items-center justify-between gap-2 border-t border-border pt-2">
            <div className="flex min-w-0 items-center gap-2">
              <button
                type="button"
                onClick={() => fileRef.current?.click()}
                disabled={Boolean(ingesting)}
                aria-label="Attach file"
                className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-border text-ink-muted hover:bg-surface-subtle hover:text-ink disabled:opacity-50"
                title="Drop or attach CSV, Parquet, JSON, RSS/XML, PDF, or DOCX"
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                  <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" />
                </svg>
              </button>
              <input
                ref={fileRef}
                type="file"
                className="hidden"
                accept=".csv,.tsv,.parquet,.json,.jsonl,.ndjson,.xml,.rss,.atom,.pdf,.docx"
                data-testid="ask-upload-input"
                onChange={(e) => {
                  const file = e.target.files?.[0]
                  if (file) void ingestFile(file)
                  e.target.value = ''
                }}
              />
              {ingesting && (
                <span
                  data-testid="ask-ingest-pill"
                  className="inline-flex items-center gap-1.5 truncate rounded-full bg-brand-soft px-2.5 py-0.5 text-xs font-medium text-brand"
                >
                  <span className="h-2 w-2 animate-pulse rounded-full bg-brand" />
                  {ingesting}
                </span>
              )}
              {!ingesting && ingestStatus && (
                <span
                  data-testid="ask-ingest-pill"
                  className={`truncate rounded-full px-2.5 py-0.5 text-xs font-medium ${
                    ingestStatus.ok ? 'bg-ok-soft text-ok' : 'bg-danger-soft text-danger'
                  }`}
                >
                  {ingestStatus.text}
                </span>
              )}
            </div>

            <div className="flex items-center gap-2">
              {onModelIdChange && (
                <ModelSelectorPill
                  value={modelId}
                  onChange={onModelIdChange}
                  disabled={busy || Boolean(ingesting)}
                  refreshKey={refreshKey}
                />
              )}
              <button
                type="submit"
                disabled={busy || Boolean(ingesting) || !prompt.trim()}
                className="h-8 shrink-0 rounded-[var(--radius-control)] bg-brand px-4 text-sm font-medium text-white transition-colors hover:bg-brand-hover disabled:opacity-40"
              >
                {busy ? 'Starting…' : 'Ask'}
              </button>
            </div>
          </div>
        </form>

        {error && (
          <div
            role="alert"
            data-testid={errorStatus === 429 ? 'budget-exceeded-banner' : 'ask-error-banner'}
            className={`rounded-[var(--radius-control)] border px-3 py-2 text-xs ${
              errorStatus === 429
                ? 'border-warn/40 bg-warn-soft text-warn'
                : 'border-danger/30 bg-danger-soft text-danger'
            }`}
          >
            {errorStatus === 429 ? (
              <span>
                <strong>Monthly quota reached:</strong> {error}. Review your usage or ask an Admin to adjust limits in Settings.
              </span>
            ) : (
              error
            )}
          </div>
        )}

        {/* Subtle single context pill */}
        <div className="flex justify-center">
          <span className="rounded-full border border-border bg-surface-subtle px-3 py-1 text-xs text-ink-muted" data-testid="ask-context-pill">
            {contextParts.join(' · ')}
          </span>
        </div>

        {/* At most 3 starter insight chips */}
        <div className="flex flex-wrap justify-center gap-2" data-testid="starter-chips">
          {chips.map((chip) => {
            const intent = 'intent_hint' in chip ? (chip as StarterQuestion).intent_hint : undefined
            return (
              <button
                key={chip.label}
                type="button"
                disabled={busy}
                title={chip.prompt}
                data-testid="starter-chip"
                data-intent={intent}
                onClick={() => void onAsk(chip.prompt)}
                className="rounded-full border border-border bg-surface px-3.5 py-1.5 text-xs font-medium text-ink-muted transition-colors hover:border-brand hover:text-brand disabled:opacity-50"
              >
                {chip.label}
              </button>
            )
          })}
        </div>

        {/* Compact auto-digest card when project sources exist */}
        {lead && (
          <div className="@container rounded-[var(--radius-card)] border border-border bg-surface p-4" data-testid="digest-card">
            <div className="flex items-center justify-between gap-2">
              <p className="text-[11px] font-medium uppercase tracking-wide text-ink-subtle">
                Latest source · {lead.source_kind}
              </p>
            </div>
            <h2 className="mt-1 text-sm font-semibold text-ink">{lead.headline}</h2>
            <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-xs text-ink-muted">
              {lead.bullets.slice(0, 3).map((b) => (
                <li key={b}>{b}</li>
              ))}
            </ul>
            {leadKpis && (
              <div className="mt-3">
                <KpiStripView items={leadKpis} />
              </div>
            )}
          </div>
        )}

        {/* Hosted-first 60-second onboarding gallery */}
        <StarterPackGallery
          status={workspaceStatus}
          principal={principal}
          onLaunched={onStarterLaunched}
          onOpenSettings={onOpenSettings}
        />
      </div>
    </section>
  )
}
