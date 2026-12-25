import type { Citation } from '../../api/types'
import { CitedMarkdown } from '../CitedMarkdown'

export type ProsConsEntry = string | { text?: string; label?: string; source_ids?: string[] }

function entryText(entry: ProsConsEntry): string {
  if (typeof entry === 'string') return entry
  return (entry.text ?? entry.label ?? '').trim()
}

function entrySources(entry: ProsConsEntry): string[] {
  if (typeof entry === 'string' || !Array.isArray(entry.source_ids)) return []
  return entry.source_ids
}

/** Balanced 2-column Strengths vs. Risks/Cons dossier card using Vernier semantic tokens. */
export function ProsConsCard({
  pros,
  cons,
  citations,
}: {
  pros: ProsConsEntry[]
  cons: ProsConsEntry[]
  citations?: Citation[]
}) {
  return (
    <div className="grid grid-cols-1 gap-4 md:grid-cols-2" data-testid="pros-cons-card">
      <section className="rounded-[var(--radius-control)] border border-border border-l-2 border-l-ok bg-ok-soft/30 p-3.5">
        <h3 className="mb-2 text-xs font-semibold tracking-wide text-ok uppercase">Strengths</h3>
        {pros.length === 0 ? (
          <p className="text-xs text-ink-subtle">No strengths recorded yet.</p>
        ) : (
          <ul className="space-y-2 text-sm text-ink">
            {pros.map((entry, idx) => {
              const text = entryText(entry)
              const sources = entrySources(entry)
              return (
                <li key={idx} className="leading-snug">
                  <CitedMarkdown text={text} citations={citations} />
                  {sources.length > 0 && (
                    <span className="mt-0.5 block text-[11px] text-ink-subtle">
                      {sources.length} source{sources.length === 1 ? '' : 's'}
                    </span>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </section>

      <section className="rounded-[var(--radius-control)] border border-border border-l-2 border-l-danger bg-danger-soft/30 p-3.5">
        <h3 className="mb-2 text-xs font-semibold tracking-wide text-danger uppercase">
          Risks &amp; Cons
        </h3>
        {cons.length === 0 ? (
          <p className="text-xs text-ink-subtle">No risks recorded yet.</p>
        ) : (
          <ul className="space-y-2 text-sm text-ink">
            {cons.map((entry, idx) => {
              const text = entryText(entry)
              const sources = entrySources(entry)
              return (
                <li key={idx} className="leading-snug">
                  <CitedMarkdown text={text} citations={citations} />
                  {sources.length > 0 && (
                    <span className="mt-0.5 block text-[11px] text-ink-subtle">
                      {sources.length} source{sources.length === 1 ? '' : 's'}
                    </span>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </section>
    </div>
  )
}
