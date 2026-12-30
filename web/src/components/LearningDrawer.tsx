import { useCallback, useEffect, useRef, useState } from 'react'

import { api } from '../api/client'
import type { AdaptationRecord, Playbook, SourceTelemetry } from '../api/learningTypes'
import type { AuthMe, ProjectSummary } from '../api/types'
import { ApiError } from '../api/client'
import { useSheet } from '../lib/sheet'
import { SkillDraftDiff } from './SkillDraftDiff'
import type { PluginRecord } from '../api/skillTypes'

const KIND_LABEL: Record<AdaptationRecord['kind'], string> = {
  project_rename: 'Project name',
  sql_pattern: 'SQL pattern',
  source_weight: 'Source weight',
  judgment_rule: 'Judgment rule',
  playbook_draft: 'Playbook draft',
  working_brief: 'Working brief',
}

const ACTION = 'min-h-9 rounded-[var(--radius-control)] border border-border bg-surface px-2.5 text-xs font-medium text-brand hover:bg-surface-subtle disabled:opacity-50'
const CARD = 'min-w-0 space-y-1 rounded-[var(--radius-card)] border border-border bg-surface p-3 [overflow-wrap:anywhere]'
const EMPTY = 'text-sm text-ink-muted'

interface LearningData {
  project: ProjectSummary
  adaptations: AdaptationRecord[]
  sources: SourceTelemetry[]
  playbooks: Playbook[]
}

type Change = (label: string, work: () => Promise<unknown>, startRun?: boolean) => Promise<void>

function AdaptationCard({ record, owned, locked, change, projectId }: {
  record: AdaptationRecord
  owned: boolean
  locked: boolean
  change: Change
  projectId: string
}) {
  const { id, kind, scope, status, summary } = record
  const rule = record.after_json.rule_text
  return (
    <li className={CARD}>
      <p className="text-xs font-semibold text-slate-600">
        {KIND_LABEL[kind]} · {scope === 'project' ? 'Project only' : owned ? 'Global' : 'Global (read-only)'}
        {status === 'rolled_back' && ' · Rolled back'}
        {status === 'disabled' && ' · Disabled'}
      </p>
      <p className="text-sm text-slate-800">{summary}</p>
      {typeof rule === 'string' && rule && rule !== summary && (
        <p className="rounded bg-slate-50 p-2 text-sm text-slate-700">{rule}</p>
      )}
      <p className="text-xs text-slate-500">{new Date(record.created_at).toLocaleDateString()}</p>
      {owned && record.evidence_run_ids.length > 0 && (
        <details className="text-xs text-slate-600">
          <summary className="cursor-pointer">Evidence runs</summary>
          <ul className="mt-1 list-disc pl-4 font-mono">{record.evidence_run_ids.map((run) => <li key={run}>{run}</li>)}</ul>
        </details>
      )}
      {owned && status === 'pending_approval' && (
        <div className="flex flex-wrap gap-2 pt-1">
          <button type="button" className={ACTION} disabled={locked} onClick={() => void change('approve this change', () => api.approveAdaptation(id, projectId, false))}>Approve</button>
          {kind === 'judgment_rule' && (
            <button type="button" className={ACTION} disabled={locked} onClick={() => void change('promote this rule', () => api.approveAdaptation(id, projectId, true))}>Promote to Global</button>
          )}
          <button type="button" className={ACTION} disabled={locked} onClick={() => void change('dismiss this change', () => api.dismissAdaptation(id, projectId))}>Dismiss</button>
        </div>
      )}
      {owned && status === 'active' && (
        <button type="button" className={ACTION} disabled={locked} onClick={() => void change('roll back this change', () => api.rollbackAdaptation(id, projectId))}>Rollback</button>
      )}
    </li>
  )
}

function PlaybookCard({ playbook, projectId, locked, change, onRun }: {
  playbook: Playbook
  projectId: string
  locked: boolean
  change: Change
  onRun: (playbook: Playbook) => Promise<void>
}) {
  return (
    <li className={CARD}>
      <p className="text-sm font-semibold text-slate-800">{playbook.name}</p>
      <p className="text-xs text-slate-500"><span className="capitalize">{playbook.status}</span> · {playbook.times_used} run(s)</p>
      <p className="text-sm text-slate-700">{playbook.description}</p>
      <details className="text-xs text-slate-600">
        <summary className="cursor-pointer">Review {playbook.steps.length} step(s)</summary>
        {playbook.trigger_pattern && <p className="mt-1">When to use: {playbook.trigger_pattern}</p>}
        <ol className="mt-1 list-decimal space-y-1 pl-4">
          {playbook.steps.map((step) => <li key={step.step_index}>{step.purpose} <code>({step.plugin_name})</code></li>)}
        </ol>
      </details>
      {playbook.project_id === projectId && playbook.status === 'draft' && (
        <button type="button" className={ACTION} disabled={locked} onClick={() => void change('activate this playbook', () => api.activatePlaybook(playbook.id, projectId))}>Activate</button>
      )}
      {playbook.project_id === projectId && playbook.status === 'active' && (
        <button type="button" className={ACTION} disabled={locked} onClick={() => void change('run this playbook', () => onRun(playbook), true)}>Run playbook</button>
      )}
    </li>
  )
}

const GROUPS = [
  { title: 'Suggested changes', empty: 'No suggestions to review.', match: (record: AdaptationRecord) => record.status === 'pending_approval' },
  { title: 'Active changes', empty: 'No active changes.', match: (record: AdaptationRecord) => record.status === 'active' },
  { title: 'History', empty: 'No rolled-back or disabled changes.', match: (record: AdaptationRecord) => record.status === 'rolled_back' || record.status === 'disabled' },
]

export function LearningDrawer({ projectId, principal, onRun, onProjectsChanged }: {
  projectId: string
  principal?: AuthMe | null
  onRun: (playbook: Playbook) => Promise<void>
  onProjectsChanged: () => void
}) {
  const { close } = useSheet()
  const [data, setData] = useState<LearningData | null>(null)
  const [learnedDrafts, setLearnedDrafts] = useState<PluginRecord[]>([])
  const [draftsError, setDraftsError] = useState<string | null>(null)
  const [openDiffId, setOpenDiffId] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [changing, setChanging] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [changeError, setChangeError] = useState<string | null>(null)
  const lifetime = useRef<AbortSignal | null>(null)
  const pending = useRef(false)
  const role = principal?.role ?? 'viewer'
  const canApprovePlugin = (plugin: PluginRecord) => {
    if (plugin.scope === 'global' || plugin.trust_tier !== 'tier_a_declarative') {
      return role === 'admin'
    }
    return role === 'approver' || role === 'admin'
  }

  const load = useCallback((signal: AbortSignal) =>
    Promise.all([api.project(projectId), api.adaptations(projectId), api.learningSources(projectId), api.playbooks(projectId)])
      .then(
        ([project, adaptations, sources, playbooks]) => {
          if (!signal.aborted) setData({ project, adaptations, sources, playbooks })
        },
        (e: unknown) => {
          if (!signal.aborted) setLoadError(`Could not load project learning: ${e instanceof Error ? e.message : String(e)}`)
        },
      )
      .finally(() => { if (!signal.aborted) setLoading(false) }),
  [projectId])

  useEffect(() => {
    const scope = new AbortController()
    lifetime.current = scope.signal
    void load(scope.signal)
    api.skillsCatalog(projectId).then(
      (res) => {
        if (!scope.signal.aborted) {
          setDraftsError(null)
          setLearnedDrafts(
            res.installed_plugins.filter(
              (p) =>
                p.source_type === 'learned' &&
                (p.status === 'draft' || Boolean(p.manifest.raw_manifest?.pending_upgrade)),
            ),
          )
        }
      },
      (e: unknown) => {
        if (scope.signal.aborted) return
        // Older v1.2 fixtures may omit /v1/skills/catalog (404); surface unexpected failures.
        if (e instanceof ApiError && e.status === 404) return
        setDraftsError(e instanceof Error ? e.message : String(e))
      },
    )
    return () => scope.abort()
  }, [load, projectId])

  const refresh = (signal: AbortSignal) => {
    setLoading(true)
    setLoadError(null)
    return load(signal)
  }

  const change: Change = async (label, work, startRun) => {
    const signal = lifetime.current
    if (pending.current || !signal || signal.aborted) return
    pending.current = true
    setChanging(true)
    setChangeError(null)
    try {
      await work()
      if (startRun) {
        if (!signal.aborted) close()
      } else {
        onProjectsChanged()
        if (!signal.aborted) await refresh(signal)
      }
    } catch (e) {
      if (!signal.aborted) setChangeError(`Could not ${label}: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      pending.current = false
      if (!signal.aborted) setChanging(false)
    }
  }

  const locked = loading || changing || loadError !== null || data?.project.status === 'archived'
  const records = data?.adaptations.filter((record) =>
    record.project_id === projectId ||
    (data.project.include_global_knowledge && record.project_id === 'global' && record.scope === 'global'),
  ) ?? []
  return (
    <div className="min-w-0 space-y-5 pb-3" data-testid="learning-drawer" aria-busy={loading || changing}>
      <div className="sticky top-0 z-10 space-y-2 bg-white pb-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="min-w-0 text-sm font-semibold text-slate-700 [overflow-wrap:anywhere]">{data?.project.name}</p>
          <button type="button" className={ACTION} disabled={loading || changing} onClick={() => {
            const signal = lifetime.current
            if (!signal || signal.aborted) return
            setChangeError(null)
            void refresh(signal)
          }}>Refresh</button>
        </div>
        {loading && <p className={EMPTY} role="status">Loading project learning…</p>}
        {changing && !loading && <p className={EMPTY} role="status">Applying change…</p>}
        {loadError && <p className="text-sm text-rose-700 [overflow-wrap:anywhere]" role="alert">{loadError}. Use Refresh to try again.</p>}
        {changeError && <p className="text-sm text-rose-700 [overflow-wrap:anywhere]" role="alert">{changeError}</p>}
      </div>
      {data && (
        <>
          <section>
            <h3 className="font-semibold text-slate-800">Project working brief</h3>
            <p className="whitespace-pre-wrap text-sm text-slate-600 [overflow-wrap:anywhere]">{data.project.goal_summary || 'No working brief yet.'}</p>
          </section>
          {GROUPS.map(({ title, empty, match }) => {
            const items = records.filter(match)
            return (
              <section key={title} className="space-y-2">
                <h3 className="font-semibold text-slate-800">{title}</h3>
                {title === 'Suggested changes' && items.some((record) => record.kind === 'judgment_rule' && record.project_id === projectId) && (
                  <p className="text-xs text-slate-500">Approve to keep a rule in this project. Promote to Global shares the rule with projects that opt in, not its evidence.</p>
                )}
                {items.length ? (
                  <ul className="space-y-2">
                    {items.map((record) => <AdaptationCard key={record.id} record={record} projectId={projectId} owned={record.project_id === projectId} locked={locked} change={change} />)}
                  </ul>
                ) : <p className={EMPTY}>{empty}</p>}
              </section>
            )
          })}
          <section className="space-y-2">
            <h3 className="font-semibold text-slate-800">Source reliability</h3>
            {data.sources.length ? (
              <ul className="space-y-2">
                {data.sources.map((source) => (
                  <li key={`${source.source_key}:${source.entity_type}`} className={CARD}>
                    <div className="flex flex-wrap items-baseline justify-between gap-x-2">
                      <span className="min-w-0 font-mono text-xs text-slate-800">{source.source_key}</span>
                      <span className="text-sm font-semibold text-slate-800">{Math.round(source.reliability_score * 100)}%</span>
                    </div>
                    <p className="text-xs text-slate-600">
                      {source.entity_type === '*' ? 'All entity types' : source.entity_type} · {source.success_calls}/{source.total_calls} successful · {source.blocked_calls} blocked · {source.cited_in_decisions} decision citation(s)
                    </p>
                  </li>
                ))}
              </ul>
            ) : <p className={EMPTY}>No source scores yet.</p>}
          </section>
          <section className="space-y-2">
            <h3 className="font-semibold text-slate-800">Playbooks</h3>
            {data.playbooks.length ? (
              <>
                <p className="text-xs text-slate-500">Playbooks start a run in Research with the usual approvals and web settings.</p>
                <ul className="space-y-2">
                  {data.playbooks.map((playbook) => <PlaybookCard key={playbook.id} playbook={playbook} projectId={projectId} locked={locked} change={change} onRun={onRun} />)}
                </ul>
              </>
            ) : <p className={EMPTY}>No playbooks yet.</p>}
          </section>
          {(learnedDrafts.length > 0 || draftsError) && (
            <section className="space-y-2" data-testid="learning-skill-drafts">
              <h3 className="font-semibold text-slate-800">Learned SKILL.md drafts</h3>
              {draftsError && (
                <p className="text-xs text-rose-700 [overflow-wrap:anywhere]" role="alert">
                  Could not load learned skill drafts: {draftsError}
                </p>
              )}
              <ul className="space-y-2">
                {learnedDrafts.map((plugin) => (
                  <li key={plugin.plugin_id} className={CARD}>
                    <p className="text-sm font-semibold text-slate-800">{plugin.display_name}</p>
                    <p className="text-xs text-slate-500">{plugin.manifest.description}</p>
                    <div className="flex flex-wrap gap-2 pt-1">
                      <button
                        type="button"
                        className={ACTION}
                        onClick={() =>
                          setOpenDiffId(openDiffId === plugin.plugin_id ? null : plugin.plugin_id)
                        }
                      >
                        {openDiffId === plugin.plugin_id ? 'Hide diff' : 'Review diff'}
                      </button>
                      {canApprovePlugin(plugin) && (
                        <button
                          type="button"
                          className={ACTION}
                          disabled={locked}
                          onClick={() =>
                            void change('approve learned skill', () => api.approvePlugin(plugin.plugin_id))
                          }
                        >
                          Approve &amp; Hot-Reload
                        </button>
                      )}
                    </div>
                    {openDiffId === plugin.plugin_id && (
                      <div className="pt-2">
                        <SkillDraftDiff pluginId={plugin.plugin_id} projectId={projectId} />
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </div>
  )
}
