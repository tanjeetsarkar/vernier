import { useState } from 'react'

import type { CitedPassage, ExecutionProvenance } from '../api/types'
import { FLAG_META, timeAgo } from '../lib/provenance'
import { useSheet } from '../lib/sheet'
import { useIsMobile } from '../lib/useMediaQuery'

/** A verbatim passage with its source link and ingestion time. */
export function PassageCard({ passage }: { passage: CitedPassage }) {
  const link = /^https?:\/\//.test(passage.source_uri)
  return (
    <div className="rounded-md border border-slate-200 p-2" data-testid="cited-passage">
      <div className="flex items-baseline gap-1.5 text-xs">
        <span className="font-semibold text-sky-700">[{passage.citation_index}]</span>
        {link ? (
          <a href={passage.source_uri} target="_blank" rel="noreferrer" className="truncate font-medium text-sky-700 underline">
            {passage.source_title}
          </a>
        ) : (
          <span className="truncate font-medium text-slate-700" title={passage.source_uri}>
            {passage.source_title}
          </span>
        )}
        <span className="ml-auto shrink-0 text-slate-400">ingested {timeAgo(passage.ingested_at)}</span>
      </div>
      <blockquote className="mt-1 border-l-2 border-slate-200 pl-2 text-xs whitespace-pre-wrap text-slate-600">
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
      className="text-[11px] text-sky-700 hover:underline"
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
    <div className="space-y-3 text-sm" data-testid="trust-details">
      {empty && <p className="text-slate-500">No queries or passages were captured for this result.</p>}
      {p.sql_queries.length > 0 && (
        <section>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Read-only SQL executed</h3>
          {p.sql_queries.map((sql) => (
            <div key={sql} className="mt-1">
              <pre className="overflow-x-auto rounded bg-slate-900 p-2 text-[11px] text-slate-100" data-testid="trust-sql">
                {sql}
              </pre>
              <CopyButton text={sql} />
            </div>
          ))}
        </section>
      )}
      {(p.rows_analyzed != null || p.filters_applied.length > 0) && (
        <section>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Coverage</h3>
          <p className="text-xs text-slate-600">
            {p.rows_analyzed != null && `${p.rows_analyzed.toLocaleString()} result row(s)`}
            {p.total_rows != null && ` from ${p.total_rows.toLocaleString()} source row(s)`}
            {p.sampled ? ' · capped by the row limit' : ' · not sampled'}
          </p>
          {p.filters_applied.length > 0 && (
            <ul className="mt-1 list-disc pl-5 text-xs text-slate-600">
              {p.filters_applied.map((f) => (
                <li key={f}>
                  <code>{f}</code>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {p.passages.length > 0 && (
        <section className="space-y-1.5">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Sources and passages</h3>
          {p.passages.map((passage) => (
            <PassageCard key={passage.source_id} passage={passage} />
          ))}
        </section>
      )}
      {p.uncertainty_flags.length > 0 && (
        <section>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Caveats</h3>
          <ul className="list-disc pl-5 text-xs text-slate-600">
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

/** "How was this calculated?": inline on desktop, a bottom sheet on phones. */
export function TrustDrawer({ provenance, title }: { provenance: ExecutionProvenance; title: string }) {
  const [open, setOpen] = useState(false)
  const mobile = useIsMobile()
  const sheet = useSheet()
  return (
    <div onClick={(e) => e.stopPropagation()}>
      <button
        type="button"
        className="text-[11px] text-slate-500 underline decoration-dotted hover:text-sky-700"
        data-testid="trust-toggle"
        aria-expanded={mobile ? undefined : open}
        onClick={() => (mobile ? sheet.open(title, <TrustDetails provenance={provenance} />) : setOpen(!open))}
      >
        How was this calculated?
      </button>
      {open && !mobile && (
        <div className="mt-2 rounded-md border border-slate-200 bg-slate-50 p-3">
          <TrustDetails provenance={provenance} />
        </div>
      )}
    </div>
  )
}
