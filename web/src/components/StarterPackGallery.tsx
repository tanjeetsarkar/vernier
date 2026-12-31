import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { AuthMe, StarterPackSummary, WorkspaceStatus } from '../api/types'

interface Props {
  status?: WorkspaceStatus | null
  principal?: AuthMe | null
  onLaunched?: (projectId: string) => void
  onOpenSettings?: () => void
}

/** Hosted-first 60-second onboarding gallery with 3 curated beachhead Starter Packs. */
export function StarterPackGallery({
  status = null,
  principal = null,
  onLaunched,
  onOpenSettings,
}: Props) {
  const [packs, setPacks] = useState<StarterPackSummary[]>([])
  const [busyId, setBusyId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const role = principal?.role ?? 'admin'
  const canLaunch = role === 'analyst' || role === 'approver' || role === 'admin'
  const showSelfHostedSetup =
    status?.deployment_mode === 'self_hosted' &&
    status?.llm_configured === false &&
    role === 'admin'

  useEffect(() => {
    if (typeof api.starterPacks !== 'function') return
    let live = true
    api.starterPacks().then(
      (res) => {
        if (live) setPacks(res)
      },
      () => {
        // Non-fatal on idle screen when onboarding endpoint is unavailable.
      },
    )
    return () => {
      live = false
    }
  }, [])

  if (packs.length === 0 && !showSelfHostedSetup) return null

  const launch = async (packId: string) => {
    setBusyId(packId)
    setError(null)
    try {
      const res = await api.launchStarterPack(packId)
      onLaunched?.(res.project_id)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <section className="space-y-3" data-testid="starter-pack-gallery">
      {showSelfHostedSetup && (
        <div
          data-testid="self-hosted-setup-banner"
          className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-card)] border border-warn/40 bg-warn-soft/50 p-3 text-xs text-ink"
        >
          <div>
            <div className="font-semibold">Finish Self-Hosted Setup</div>
            <p className="text-ink-muted">
              Add an LLM provider API key (encrypted locally) so follow-up runs and Playbooks can execute.
            </p>
          </div>
          {onOpenSettings && (
            <button
              type="button"
              onClick={onOpenSettings}
              className="rounded-[var(--radius-control)] bg-brand px-3 py-1.5 font-medium text-white hover:bg-brand-hover"
            >
              Configure Provider
            </button>
          )}
        </div>
      )}

      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wide text-ink-subtle">
            Start in 60 Seconds — Curated Starter Briefs
          </h2>
          <p className="text-[11px] text-ink-muted">
            Pre-populated with sample data, a Living Brief, Connections graph, and 2 ready-to-run Playbooks.
          </p>
        </div>
      </div>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-xs text-danger">
          {error}
        </p>
      )}

      <div className="grid gap-3 md:grid-cols-3">
        {packs.map((pack) => (
          <article
            key={pack.pack_id}
            data-testid={`starter-pack-card-${pack.pack_id}`}
            className="flex flex-col justify-between gap-3 rounded-[var(--radius-card)] border border-border bg-surface p-3.5 text-xs transition-colors hover:border-brand/60"
          >
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="rounded-full bg-brand-soft px-2 py-0.5 text-[10px] font-medium text-brand">
                  {pack.persona}
                </span>
                <span className="font-mono text-[10px] text-ink-subtle">{pack.slot_count} sections</span>
              </div>
              <h3 className="text-sm font-semibold text-ink">{pack.name}</h3>
              <p className="text-[11px] text-ink-muted">{pack.tagline}</p>
              <div className="flex flex-wrap gap-1 pt-1">
                {pack.playbook_names.map((pb) => (
                  <span
                    key={pb}
                    className="rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px] text-ink-muted"
                  >
                    /{pb}
                  </span>
                ))}
              </div>
            </div>
            <button
              type="button"
              data-testid={`launch-starter-${pack.pack_id}`}
              disabled={!canLaunch || busyId !== null}
              onClick={() => void launch(pack.pack_id)}
              title={canLaunch ? 'Launch pre-populated project' : 'Requires Analyst role'}
              className="w-full rounded-[var(--radius-control)] border border-brand bg-brand-soft px-3 py-1.5 font-medium text-brand transition-colors hover:bg-brand hover:text-white disabled:opacity-50"
            >
              {busyId === pack.pack_id ? 'Provisioning…' : canLaunch ? 'Launch Starter Brief' : 'Analyst Role Required'}
            </button>
          </article>
        ))}
      </div>
    </section>
  )
}
