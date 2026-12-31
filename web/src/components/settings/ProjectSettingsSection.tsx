import { useEffect, useState } from 'react'

import { api } from '../../api/client'
import type { ProjectSettingsResponse } from '../../api/settingsTypes'

interface Props {
  projectId: string
  isAdmin: boolean
}

function fmtTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`
  return String(n)
}

export function ProjectSettingsSection({ projectId, isAdmin }: Props) {
  const [data, setData] = useState<ProjectSettingsResponse | null>(null)
  const [loadedProjectId, setLoadedProjectId] = useState<string | null>(null)
  const [activePackId, setActivePackId] = useState('general')
  const [webEnabled, setWebEnabled] = useState(false)
  const [enabledSkills, setEnabledSkills] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const loading = loadedProjectId !== projectId

  useEffect(() => {
    let live = true
    api.projectSettings(projectId).then(
      (res) => {
        if (!live) return
        setData(res)
        setActivePackId(res.active_pack_id)
        setWebEnabled(res.web_search_enabled)
        setEnabledSkills(res.enabled_skill_ids)
        setError(null)
        setLoadedProjectId(projectId)
      },
      (e: unknown) => {
        if (!live) return
        setError(e instanceof Error ? e.message : String(e))
        setLoadedProjectId(projectId)
      },
    )
    return () => {
      live = false
    }
  }, [projectId])

  const toggleSkill = (skillId: string) => {
    setEnabledSkills((prev) =>
      prev.includes(skillId) ? prev.filter((id) => id !== skillId) : [...prev, skillId],
    )
  }

  const handleSave = async () => {
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const updated = await api.updateProjectSettings(projectId, {
        active_pack_id: activePackId,
        enabled_skill_ids: enabledSkills,
        ...(isAdmin ? { web_search_enabled: webEnabled } : {}),
      })
      setData(updated)
      setActivePackId(updated.active_pack_id)
      setWebEnabled(updated.web_search_enabled)
      setEnabledSkills(updated.enabled_skill_ids)
      setNotice('Project settings saved.')
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <p className="text-xs text-ink-muted">Loading project settings…</p>
  if (!data) {
    return (
      <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-xs text-danger">
        {error ?? 'Project settings unavailable.'}
      </p>
    )
  }

  const budget = data.budget
  return (
    <div className="max-w-2xl space-y-5 text-xs" data-testid="settings-project">
      <div>
        <h2 className="text-base font-semibold text-ink">Project Settings</h2>
        <p className="mt-0.5 text-ink-muted">
          Active Research Pack, web access, enabled playbooks, and monthly token usage for this project.
        </p>
      </div>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
          {error}
        </p>
      )}
      {notice && <p className="rounded-[var(--radius-control)] bg-ok-soft px-3 py-2 text-ok">{notice}</p>}

      <section className="space-y-2 rounded-[var(--radius-card)] border border-border bg-surface p-4">
        <div className="flex items-center justify-between">
          <h3 className="font-semibold text-ink">Project Monthly Budget ({budget.month})</h3>
          <span
            className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
              budget.exceeded
                ? 'bg-danger-soft text-danger'
                : budget.warn
                  ? 'bg-warn-soft text-warn'
                  : 'bg-surface-subtle text-ink-muted'
            }`}
          >
            {budget.exceeded ? 'Limit reached' : budget.warn ? 'Approaching limit' : 'Healthy'}
          </span>
        </div>
        <div className="flex justify-between font-mono text-[11px] text-ink-muted">
          <span>Tokens used</span>
          <span>
            {fmtTokens(budget.tokens_used)}
            {budget.monthly_token_budget > 0
              ? ` / ${fmtTokens(budget.monthly_token_budget)}`
              : ' (unlimited)'}
          </span>
        </div>
      </section>

      <section className="space-y-3 rounded-[var(--radius-card)] border border-border bg-surface p-4">
        <label className="block space-y-1">
          <span className="font-semibold text-ink">Active Research Pack</span>
          <select
            value={activePackId}
            data-testid="project-pack-select"
            onChange={(e) => setActivePackId(e.target.value)}
            className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
          >
            {data.available_packs.map((p) => (
              <option key={p.pack_id} value={p.pack_id}>
                {p.name} ({p.pack_id})
              </option>
            ))}
          </select>
        </label>

        <label className={`flex items-center gap-2 ${isAdmin ? 'cursor-pointer text-ink' : 'text-ink-subtle'}`}>
          <input
            type="checkbox"
            checked={webEnabled}
            disabled={!isAdmin}
            onChange={(e) => setWebEnabled(e.target.checked)}
            className="accent-brand"
          />
          Allow public web search (workspace setting{isAdmin ? '' : ', admin only'})
          {!data.web_search_configured && (
            <span className="text-[11px] text-ink-subtle">— search provider not configured</span>
          )}
        </label>
      </section>

      <section className="space-y-2 rounded-[var(--radius-card)] border border-border bg-surface p-4">
        <h3 className="font-semibold text-ink">Enabled Playbooks (Skills)</h3>
        {data.available_skills.length === 0 ? (
          <p className="text-[11px] text-ink-subtle">No active skills installed for this project yet.</p>
        ) : (
          <div className="space-y-1.5">
            {data.available_skills.map((s) => (
              <label key={s.skill_id} className="flex cursor-pointer items-start gap-2 rounded border border-border/60 p-2">
                <input
                  type="checkbox"
                  checked={enabledSkills.includes(s.skill_id)}
                  onChange={() => toggleSkill(s.skill_id)}
                  className="mt-0.5 accent-brand"
                />
                <span>
                  <span className="font-medium text-ink">{s.name}</span>
                  <span className="block text-[11px] text-ink-subtle">{s.description}</span>
                </span>
              </label>
            ))}
          </div>
        )}
      </section>

      <button
        type="button"
        disabled={saving}
        onClick={() => void handleSave()}
        className="rounded-[var(--radius-control)] bg-brand px-4 py-2 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
      >
        {saving ? 'Saving…' : 'Save Project Settings'}
      </button>
    </div>
  )
}
