import { useState } from 'react'

import type { ApprovalItem } from '../lib/timeline'

interface Props {
  approval: ApprovalItem
  onDecide: (approval: ApprovalItem, decision: 'approved' | 'rejected', note: string) => Promise<void>
}

/** Inline human-in-the-loop gate: actions never run until the user approves them here. */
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
      className={`rounded-lg border p-3 ${resolved ? 'border-slate-200 bg-slate-50' : 'border-amber-300 bg-amber-50'}`}
      data-testid="approval-card"
    >
      <div className="flex items-center gap-2">
        <span>✋</span>
        <span className="font-semibold text-slate-800">{approval.label}</span>
        {resolved && (
          <span
            className={`ml-auto rounded-full px-2 py-0.5 text-xs font-medium ${
              resolved === 'approved' ? 'bg-emerald-100 text-emerald-700' : 'bg-rose-100 text-rose-700'
            }`}
          >
            {resolved}
          </span>
        )}
      </div>
      <p className="mt-1 text-sm text-slate-600">{approval.reason}</p>
      {approval.details.length > 0 && (
        <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 text-xs">
          {approval.details.map((d, i) => (
            <div key={i} className="contents">
              <dt className="text-slate-500">{d.label}</dt>
              <dd className="break-all font-mono text-slate-700">{d.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {!resolved && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input
            className="min-w-40 flex-1 rounded border border-slate-300 px-2 py-1 text-sm"
            placeholder="Optional note for the model"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <button
            type="button"
            className="rounded bg-emerald-600 px-3 py-1 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
            disabled={busy}
            onClick={() => void decide('approved')}
          >
            Approve
          </button>
          <button
            type="button"
            className="rounded bg-white px-3 py-1 text-sm font-medium text-rose-700 ring-1 ring-rose-300 hover:bg-rose-50 disabled:opacity-50"
            disabled={busy}
            onClick={() => void decide('rejected')}
          >
            Reject
          </button>
        </div>
      )}
      {resolved && approval.note && <p className="mt-1 text-xs text-slate-500">Note: {approval.note}</p>}
      {error && <p className="mt-2 text-sm text-rose-600">{error}</p>}
    </div>
  )
}
