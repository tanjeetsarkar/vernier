import { useState } from 'react'

import type { CitedPassage, ExecutionProvenance } from '../api/types'
import { FLAG_META, timeAgo } from '../lib/provenance'
import { useSheet } from '../lib/sheet'

/** A verbatim passage with its source link and ingestion time. */
export function PassageCard({ passage }: { passage: CitedPassage }) {
  const link = /^https?:\/\//.test(passage.source_uri)
  return (
    <div className="rounded-[var(--radius-control)] border border-border bg-surface p-2.5" data-testid="cited-passage">
      <div className="flex items-baseline gap-1.5 text-xs">
        <span className="font-semibold text-brand">[{passage.citation_index}]</span>
        {link ? (
          <a href={passage.source_uri} target="_blank" rel="noreferrer" className="truncate font-medium text-brand underline">
            {passage.source_title}
          </a>
        ) : (
          <span className="truncate font-medium text-ink" title={passage.source_uri}>
            {passage.source_title}
          </span>
        )}
        <span className="ml-auto shrink-0 text-ink-subtle">ingested {timeAgo(passage.ingested_at)}</span>
      </div>
      <blockquote className="mt-1.5 border-l-2 border-border-strong pl-2 text-xs whitespace-pre-wrap text-ink-muted">
        {passage.excerpt}
      </blockquote>
    </div>
  )
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      type="button"
      className="text-[11px] font-medium text-brand hover:underline"
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => setCopied(true))
      }}
    >
      {copied ? 'Copied' : 'Copy'}
    </button>
  )
}

/** Everything the app actually executed and read for a result. */
export function TrustDetails({ provenance }: { provenance: ExecutionProvenance }) {
  const p = provenance
  const empty = !p.sql_queries.length && !p.passages.length && p.rows_analyzed == null
  return (
    <div className="space-y-4 text-sm" data-testid="trust-details">
      {empty && <p className="text-ink-muted">No queries or passages were captured for this result.</p>}
      {p.sql_queries.length > 0 && (
        <section>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">Read-only SQL executed</h3>
          {p.sql_queries.map((sql) => (
            <div key={sql} className="mt-1.5">
              <pre
                className="overflow-x-auto rounded-[var(--radius-control)] bg-ink p-2.5 font-mono text-[11px] text-canvas"
                data-testid="trust-sql"
              >
                {sql}
              </pre>
              <CopyButton text={sql} />
            </div>
          ))}
        </section>
      )}
      {(p.rows_analyzed != null || p.filters_applied.length > 0) && (
        <section>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">Coverage</h3>
          <p className="text-xs text-ink-muted">
            {p.rows_analyzed != null && `${p.rows_analyzed.toLocaleString()} result row(s)`}
            {p.total_rows != null && ` from ${p.total_rows.toLocaleString()} source row(s)`}
            {p.sampled ? ' · capped by the row limit' : ' · not sampled'}
          </p>
          {p.filters_applied.length > 0 && (
            <ul className="mt-1 list-disc pl-5 text-xs text-ink-muted">
              {p.filters_applied.map((f) => (
                <li key={f}>
                  <code className="font-mono">{f}</code>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {p.passages.length > 0 && (
        <section className="space-y-1.5">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">Sources and passages</h3>
          {p.passages.map((passage) => (
            <PassageCard key={passage.source_id} passage={passage} />
          ))}
        </section>
      )}
      {p.uncertainty_flags.length > 0 && (
        <section>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">Caveats</h3>
          <ul className="list-disc pl-5 text-xs text-ink-muted">
            {p.uncertainty_flags.map((f) => (
              <li key={f}>
                <strong>{FLAG_META[f].label}:</strong> {FLAG_META[f].help}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  )
}

/** Contextual slide-over trigger (right drawer on desktop, bottom sheet on mobile). */
export function TrustDrawer({ provenance, title, label = 'Verify sources & SQL' }: {
  provenance: ExecutionProvenance
  title: string
  label?: string
}) {
  const sheet = useSheet()
  return (
    <button
      type="button"
      className="text-[11px] font-medium text-ink-muted underline decoration-dotted underline-offset-2 hover:text-brand"
      data-testid="trust-toggle"
      onClick={(e) => {
        e.stopPropagation()
        sheet.open(title, <TrustDetails provenance={provenance} />)
      }}
    >
      {label}
    </button>
  )
}
