import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { SkillDiffResponse } from '../api/skillTypes'

/**
 * Displays the unified Markdown diff, trigger metadata, evidence runs, and version
 * history for a learned `SKILL.md` draft or pending plugin upgrade.
 */
export function SkillDraftDiff({
  pluginId,
  projectId,
}: {
  pluginId: string
  projectId: string
}) {
  const [diff, setDiff] = useState<SkillDiffResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    api.skillDiff(pluginId, projectId).then(
      (res) => {
        if (active) setDiff(res)
      },
      (e: unknown) => {
        if (active) setError(e instanceof Error ? e.message : String(e))
      },
    )
    return () => {
      active = false
    }
  }, [pluginId, projectId])

  if (error) {
    return (
      <p role="alert" className="text-xs text-danger">
        Could not load diff: {error}
      </p>
    )
  }
  if (!diff) {
    return <p className="text-xs text-ink-muted">Loading diff…</p>
  }

  const lines = diff.unified_diff ? diff.unified_diff.split('\n') : diff.proposed_md.split('\n').map((l) => `+${l}`)

  return (
    <div className="space-y-2 text-xs" data-testid={`skill-diff-${pluginId}`}>
      <div className="flex flex-wrap items-center gap-2 text-ink-muted">
        <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-medium text-ink">
          Origin: {diff.origin}
        </span>
        {diff.trigger && (
          <span className="rounded-full bg-brand-soft px-2 py-0.5 font-mono text-[10px] text-brand">
            {diff.trigger}
          </span>
        )}
      </div>
      {diff.evidence_run_ids.length > 0 && (
        <p className="text-[11px] text-ink-muted">
          Evidence runs:{' '}
          <span className="font-mono text-ink">{diff.evidence_run_ids.join(', ')}</span>
        </p>
      )}
      <pre className="max-h-56 overflow-auto rounded-[var(--radius-control)] border border-border bg-surface-subtle p-2 font-mono text-[11px] leading-relaxed">
        {lines.map((line, idx) => {
          const cls = line.startsWith('+') && !line.startsWith('+++')
            ? 'text-ok'
            : line.startsWith('-') && !line.startsWith('---')
              ? 'text-danger'
              : line.startsWith('@@')
                ? 'text-brand'
                : 'text-ink-muted'
          return (
            <div key={idx} className={cls}>
              {line || ' '}
            </div>
          )
        })}
      </pre>
      {diff.versions.length > 0 && (
        <div className="text-[11px] text-ink-muted">
          Versions:{' '}
          {diff.versions.map((v) => `${v.version} (${v.bundle_sha256.slice(0, 8)})`).join(' · ')}
        </div>
      )}
    </div>
  )
}
