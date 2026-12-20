import type { ExecutionProvenance } from '../api/types'
import { FLAG_META, newestFreshness, timeAgo } from '../lib/provenance'

const KIND_LABEL: Record<string, string> = { ds: 'dataset', doc: 'document' }

/** One line under a view or answer: sources, row coverage, freshness, and uncertainty pills. */
export function FreshnessStrip({ provenance }: { provenance: ExecutionProvenance }) {
  const titles = new Map(provenance.passages.map((p) => [p.source_id, p.source_title]))
  const sources = Object.keys(provenance.data_freshness)
  const newest = newestFreshness(provenance)
  const parts: string[] = []
  if (provenance.total_rows != null) parts.push(`${provenance.total_rows.toLocaleString()} source rows`)
  else if (provenance.rows_analyzed != null) parts.push(`${provenance.rows_analyzed.toLocaleString()} rows`)
  if (newest) parts.push(`Updated ${timeAgo(newest)}`)
  if (!sources.length && !parts.length && !provenance.uncertainty_flags.length) return null
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500" data-testid="freshness-strip">
      {sources.slice(0, 3).map((id) => (
        <span key={id} className="max-w-[12rem] truncate rounded bg-slate-100 px-1.5 py-0.5 text-slate-600" title={id}>
          {titles.get(id) ?? KIND_LABEL[id.split('_')[0]] ?? id}
        </span>
      ))}
      {sources.length > 3 && <span>+{sources.length - 3}</span>}
      {parts.length > 0 && <span>{parts.join(' · ')}</span>}
      {provenance.sampled && <span className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-800">sampled</span>}
      {provenance.uncertainty_flags.map((flag) => (
        <span
          key={flag}
          title={FLAG_META[flag].help}
          data-testid="uncertainty-flag"
          className={`rounded px-1.5 py-0.5 ${FLAG_META[flag].severe ? 'bg-rose-50 text-rose-700' : 'bg-amber-50 text-amber-800'}`}
        >
          {FLAG_META[flag].label}
        </span>
      ))}
    </div>
  )
}
