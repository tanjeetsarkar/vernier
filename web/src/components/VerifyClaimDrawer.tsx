import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { BlockProvenanceResponse } from '../api/reportTypes'
import type { ExecutionProvenance } from '../api/types'
import { TrustDetails } from './TrustDrawer'
import { TableView } from './views/TableView'

interface Props {
  projectId: string
  blockId: string
  blockTitle: string
  fallbackProvenance?: ExecutionProvenance | null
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

/**
 * Persistent Claim Provenance drawer backed by `GET /v1/projects/{id}/report/blocks/{block_id}/provenance`.
 * Works across page reloads and historical report versions — showing exact SQL queries,
 * immutable Silver Parquet `snapshot_id`s (+ 5-row previews), document quotes, and run lineage.
 */
export function VerifyClaimDrawer({
  projectId,
  blockId,
  blockTitle,
  fallbackProvenance = null,
}: Props) {
  const fetchKey = `${projectId}:${blockId}`
  const [state, setState] = useState<{
    key: string
    data: BlockProvenanceResponse | null
    error: string | null
  } | null>(null)

  const loading = state?.key !== fetchKey
  const data = state?.key === fetchKey ? state.data : null
  const error = state?.key === fetchKey ? state.error : null

  useEffect(() => {
    let live = true
    api.blockProvenance(projectId, blockId).then(
      (res) => {
        if (live) setState({ key: fetchKey, data: res, error: null })
      },
      (err: unknown) => {
        if (live) {
          setState({
            key: fetchKey,
            data: null,
            error: err instanceof Error ? err.message : String(err),
          })
        }
      },
    )
    return () => {
      live = false
    }
  }, [projectId, blockId, fetchKey])

  if (loading) {
    return (
      <p className="text-xs text-ink-muted" data-testid="verify-claim-loading">
        Loading provenance for “{blockTitle}”…
      </p>
    )
  }

  if (error || !data) {
    if (fallbackProvenance) {
      return (
        <div className="space-y-3" data-testid="verify-claim-fallback">
          <p className="rounded-[var(--radius-control)] bg-warn-soft px-2.5 py-1.5 text-xs text-warn">
            Live block provenance unavailable ({error ?? 'missing'}); showing active run snapshot.
          </p>
          <TrustDetails provenance={fallbackProvenance} />
        </div>
      )
    }
    return (
      <p
        role="alert"
        data-testid="verify-claim-error"
        className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-xs text-danger"
      >
        {error ?? 'No provenance available for this section.'}
      </p>
    )
  }

  const runs = data.version_runs ?? []
  const passages = data.passages ?? []
  const isEmpty =
    data.sql_queries.length === 0 &&
    data.snapshots.length === 0 &&
    data.documents.length === 0 &&
    data.rich_viz_backing.length === 0 &&
    passages.length === 0 &&
    runs.length === 0

  return (
    <div className="space-y-4 text-xs" data-testid="verify-claim-drawer">
      <div className="flex flex-wrap gap-1.5 text-[11px] text-ink-muted">
        <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-mono">
          block: {data.block_id}
        </span>
        {data.slot_id && (
          <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-mono">
            slot: {data.slot_id}
          </span>
        )}
        <span className="rounded-full bg-surface-subtle px-2 py-0.5">
          {data.source_ids.length} source(s)
        </span>
      </div>

      {isEmpty && (
        <p className="text-ink-muted">
          No SQL queries, snapshots, or cited documents were recorded for this section.
        </p>
      )}

      {data.sql_queries.length > 0 && (
        <section className="space-y-2" data-testid="verify-sql-section">
          <h3 className="text-[11px] font-semibold uppercase tracking-wide text-ink-subtle">
            Read-only SQL executed
          </h3>
          {data.sql_queries.map((sql) => (
            <div key={sql} className="space-y-1">
              <pre className="overflow-x-auto rounded-[var(--radius-control)] bg-ink p-2.5 font-mono text-[11px] text-canvas">
                {sql}
              </pre>
              <CopyButton text={sql} />
            </div>
          ))}
        </section>
      )}

      {data.snapshots.length > 0 && (
        <section className="space-y-2" data-testid="verify-snapshots-section">
          <h3 className="text-[11px] font-semibold uppercase tracking-wide text-ink-subtle">
            Backing Silver Parquet snapshots
          </h3>
          {data.snapshots.map((snap) => (
            <div
              key={snap.dataset_id}
              className="space-y-2 rounded-[var(--radius-control)] border border-border bg-surface p-2.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <span className="font-semibold text-ink">{snap.name}</span>
                <span className="font-mono text-[10px] text-ink-subtle">
                  {snap.row_count.toLocaleString()} rows
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5 font-mono text-[10px] text-ink-muted">
                <span>{snap.dataset_id}</span>
                {snap.snapshot_id && <span>· snap: {snap.snapshot_id}</span>}
                {snap.blob_hash && <span>· sha: {snap.blob_hash.slice(0, 12)}</span>}
              </div>
              {snap.sample_rows && snap.sample_rows.length > 0 && snap.columns && snap.columns.length > 0 && (
                <details>
                  <summary className="cursor-pointer font-medium text-brand hover:underline">
                    Preview sample rows ({snap.sample_rows.length})
                  </summary>
                  <div className="mt-2">
                    <TableView columns={snap.columns} rows={snap.sample_rows} />
                  </div>
                </details>
              )}
              {snap.preview_note && (
                <p className="text-[10px] text-ink-subtle">Preview note: {snap.preview_note}</p>
              )}
            </div>
          ))}
        </section>
      )}

      {data.rich_viz_backing.length > 0 && (
        <section className="space-y-2" data-testid="verify-viz-section">
          <h3 className="text-[11px] font-semibold uppercase tracking-wide text-ink-subtle">
            Charts &amp; visualizations
          </h3>
          {data.rich_viz_backing.map((rv) => (
            <div
              key={rv.viz_id}
              className="space-y-1 rounded-[var(--radius-control)] border border-border bg-surface p-2.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <span className="font-medium text-ink">{rv.title}</span>
                <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-[10px] text-ink-muted">
                  {rv.viz_type} · {rv.row_count} row(s)
                </span>
              </div>
              {rv.snapshot_id && (
                <p className="font-mono text-[10px] text-ink-muted">snapshot: {rv.snapshot_id}</p>
              )}
              {rv.backing_sql && (
                <pre className="overflow-x-auto rounded bg-surface-subtle p-1.5 font-mono text-[10px] text-ink">
                  {rv.backing_sql}
                </pre>
              )}
            </div>
          ))}
        </section>
      )}

      {data.documents.length > 0 && (
        <section className="space-y-2" data-testid="verify-docs-section">
          <h3 className="text-[11px] font-semibold uppercase tracking-wide text-ink-subtle">
            Source documents &amp; quotes
          </h3>
          {data.documents.map((doc) => {
            const safeLink = doc.archived_url && /^https?:\/\//.test(doc.archived_url) ? doc.archived_url : null
            return (
              <div
                key={doc.doc_id}
                className="space-y-1.5 rounded-[var(--radius-control)] border border-border bg-surface p-2.5"
              >
                <div className="flex flex-wrap items-baseline justify-between gap-1.5">
                  {safeLink ? (
                    <a
                      href={safeLink}
                      target="_blank"
                      rel="noreferrer"
                      className="font-medium text-brand underline"
                    >
                      {doc.title}
                    </a>
                  ) : (
                    <span className="font-medium text-ink">{doc.title}</span>
                  )}
                  <span className="font-mono text-[10px] text-ink-subtle">{doc.doc_id}</span>
                </div>
                <div className="flex flex-wrap gap-2 font-mono text-[10px] text-ink-subtle">
                  {doc.ingested_at && <span>fetched: {doc.ingested_at}</span>}
                  {doc.content_hash && <span>sha: {doc.content_hash.slice(0, 12)}</span>}
                  {doc.page_count && <span>{doc.page_count} pages</span>}
                  {doc.page_hint && <span>{doc.page_hint}</span>}
                </div>
                {doc.excerpt && (
                  <blockquote className="border-l-2 border-brand/50 pl-2 text-[11px] whitespace-pre-wrap text-ink-muted">
                    {doc.excerpt}
                  </blockquote>
                )}
              </div>
            )
          })}
        </section>
      )}

      {passages.length > 0 && data.documents.length === 0 && (
        <section className="space-y-1.5">
          <h3 className="text-[11px] font-semibold uppercase tracking-wide text-ink-subtle">
            Retrieved passages
          </h3>
          {passages.map((p) => (
            <blockquote
              key={`${p.source_id}:${p.citation_index}`}
              className="rounded-[var(--radius-control)] border border-border bg-surface p-2 text-[11px] text-ink-muted"
            >
              <span className="font-semibold text-brand">[{p.citation_index}]</span>{' '}
              <span className="font-medium text-ink">{p.source_title}</span>
              <p className="mt-1 whitespace-pre-wrap">{p.excerpt}</p>
            </blockquote>
          ))}
        </section>
      )}

      {runs.length > 0 && (
        <section className="space-y-1.5" data-testid="verify-runs-section">
          <h3 className="text-[11px] font-semibold uppercase tracking-wide text-ink-subtle">
            Triggering runs &amp; caveats
          </h3>
          {runs.map((r) => (
            <div
              key={r.run_id}
              className="space-y-1 rounded-[var(--radius-control)] border border-border bg-surface-subtle/50 p-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-1 font-mono text-[10px] text-ink-muted">
                <span>
                  {r.version != null ? `v${r.version} · ` : ''}
                  {r.run_id}
                </span>
                {r.rows_analyzed != null && (
                  <span>
                    {r.rows_analyzed.toLocaleString()} row(s)
                    {r.total_rows != null ? ` / ${r.total_rows.toLocaleString()}` : ''}
                    {r.sampled ? ' (sampled)' : ''}
                  </span>
                )}
              </div>
              {r.prompt && <p className="text-[11px] text-ink">{r.prompt}</p>}
              {r.uncertainty_flags && r.uncertainty_flags.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {r.uncertainty_flags.map((f) => (
                    <span
                      key={f}
                      className="rounded-full bg-warn-soft px-2 py-0.5 font-mono text-[10px] text-warn"
                    >
                      {f}
                    </span>
                  ))}
                </div>
              )}
            </div>
          ))}
        </section>
      )}
    </div>
  )
}
