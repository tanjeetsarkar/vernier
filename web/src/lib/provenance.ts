// Pure helpers behind the trust UI: [N] → passage mapping, flag labels, and freshness text.

import type { Citation, CitedPassage, ExecutionProvenance, UncertaintyFlag } from '../api/types'

export const FLAG_META: Record<UncertaintyFlag, { label: string; severe: boolean; help: string }> = {
  partial_coverage: {
    label: 'Partial coverage',
    severe: false,
    help: 'A query hit the row limit, so results were capped.',
  },
  source_blocked: {
    label: 'Source blocked',
    severe: true,
    help: 'A web page could not be fetched (blocked, failed, or empty).',
  },
  stale_source: { label: 'Stale source', severe: false, help: 'A source was ingested more than 30 days ago.' },
  low_confidence: {
    label: 'Low confidence',
    severe: false,
    help: 'A document search found no matching passages.',
  },
  unverified_claim: {
    label: 'Unverified claim',
    severe: true,
    help: 'The answer cited an ID that no tool returned in this run.',
  },
}

/**
 * The passage behind pill [n]: it must carry index n AND belong to the n-th cited source,
 * so a pill can never open evidence from a different source.
 */
export function passageFor(
  provenance: ExecutionProvenance | null | undefined,
  citations: Citation[],
  n: number,
): CitedPassage | null {
  const cited = citations[n - 1]
  if (!provenance || !cited) return null
  return provenance.passages.find((p) => p.citation_index === n && p.source_id === cited.id) ?? null
}

export function timeAgo(iso: string, now: number = Date.now()): string {
  const minutes = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60000))
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.round(minutes / 60)
  if (hours < 48) return `${hours}h ago`
  return `${Math.round(hours / 24)}d ago`
}

/** The most recent ingestion time among the sources used, or null. */
export function newestFreshness(provenance: ExecutionProvenance): string | null {
  const times = Object.values(provenance.data_freshness)
  if (!times.length) return null
  return times.reduce((a, b) => (new Date(a) > new Date(b) ? a : b))
}
