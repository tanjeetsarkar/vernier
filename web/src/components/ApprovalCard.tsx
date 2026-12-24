import { useState } from 'react'

import type { ApprovalItem } from '../lib/timeline'

interface Props {
  approval: ApprovalItem
  onDecide: (approval: ApprovalItem, decision: 'approved' | 'rejected', note: string) => Promise<void>
}

/** Inline human-in-the-loop gate: actions never run until explicitly approved here. */
export function ApprovalCard({ approval, onDecide }: Props) {
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const decide = async (decision: 'approved' | 'rejected') => {
    setBusy(true)
    setError(null)
    try {
      await onDecide(approval, decision, note)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const resolved = approval.resolution
  return (
    <div
      className={`rounded-[var(--radius-card)] border p-3 ${
        resolved ? 'border-border bg-surface-subtle' : 'border-accent/40 bg-accent-soft/50'
      }`}
      data-testid="approval-card"
    >
      <div className="flex items-center gap-2">
        <span className="h-2 w-2 shrink-0 rounded-full bg-accent" aria-hidden />
        <span className="text-sm font-semibold text-ink">{approval.label}</span>
        {resolved && (
          <span
            className={`ml-auto rounded-full px-2 py-0.5 text-[11px] font-medium capitalize ${
              resolved === 'approved' ? 'bg-ok-soft text-ok' : 'bg-danger-soft text-danger'
            }`}
          >
            {resolved}
          </span>
        )}
      </div>
      <p className="mt-1 text-xs text-ink-muted">{approval.reason}</p>
      {approval.details.length > 0 && (
        <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
          {approval.details.map((d, i) => (
            <div key={i} className="contents">
              <dt className="text-ink-subtle">{d.label}</dt>
              <dd className="break-all font-mono text-ink">{d.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {!resolved && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input
            className="min-w-36 flex-1 rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs text-ink placeholder:text-ink-subtle focus:border-brand focus:outline-none"
            placeholder="Optional note"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <button
            type="button"
            className="rounded-[var(--radius-control)] bg-brand px-3 py-1 text-xs font-medium text-white hover:bg-brand-hover disabled:opacity-50"
            disabled={busy}
            onClick={() => void decide('approved')}
          >
            Approve
          </button>
          <button
            type="button"
            className="rounded-[var(--radius-control)] border border-danger/40 bg-surface px-3 py-1 text-xs font-medium text-danger hover:bg-danger-soft disabled:opacity-50"
            disabled={busy}
            onClick={() => void decide('rejected')}
          >
            Reject
          </button>
        </div>
      )}
      {resolved && approval.note && <p className="mt-1 text-xs text-ink-muted">Note: {approval.note}</p>}
      {error && <p className="mt-2 text-xs text-danger">{error}</p>}
    </div>
  )
}
