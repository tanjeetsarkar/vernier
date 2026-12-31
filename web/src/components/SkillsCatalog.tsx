import { useEffect, useState, type FormEvent } from 'react'

import { api } from '../api/client'
import type { PluginRecord, UnifiedSkillsCatalogResponse } from '../api/skillTypes'
import type { AuthMe } from '../api/types'
import { PlaybookBuilderModal } from './PlaybookBuilderModal'
import { SkillDraftDiff } from './SkillDraftDiff'

const TIER_LABEL: Record<PluginRecord['trust_tier'], string> = {
  tier_a_declarative: 'Tier A · Declarative',
  tier_b_sandbox: 'Tier B · Sandbox',
  tier_c_mcp: 'Tier C · MCP',
}

/**
 * Unified Skills Catalog combining built-in domain packs (projected as skills),
 * runtime-installed Claude Code / agentskills.io plugins, and Reflector drafts.
 */
export function SkillsCatalog({
  projectId = 'prj_default',
  principal,
  initialSection = 'active',
}: {
  projectId?: string
  principal?: AuthMe | null
  initialSection?: 'active' | 'drafts'
}) {
  const [catalog, setCatalog] = useState<UnifiedSkillsCatalogResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [expandedDiff, setExpandedDiff] = useState<string | null>(null)
  const [section, setSection] = useState<'active' | 'drafts'>(initialSection)
  const [showBuilder, setShowBuilder] = useState(false)

  const [sourceSlug, setSourceSlug] = useState('')
  const [sourceRef, setSourceRef] = useState('main')
  const [installBusy, setInstallBusy] = useState(false)
  const [installMsg, setInstallMsg] = useState<string | null>(null)

  const role = principal?.role ?? 'viewer'
  const isAdmin = role === 'admin'
  const canInstall = role === 'analyst' || role === 'approver' || role === 'admin'
  const canApproveTierA = role === 'approver' || role === 'admin'

  const load = () =>
    api.skillsCatalog(projectId).then(
      (res) => {
        setCatalog(res)
        setError(null)
      },
      (e: unknown) => setError(e instanceof Error ? e.message : String(e)),
    )

  useEffect(() => {
    void load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId])

  const canManagePlugin = (plugin: PluginRecord) => {
    if (plugin.scope === 'global' || plugin.trust_tier !== 'tier_a_declarative') {
      return isAdmin
    }
    return canApproveTierA
  }

  const runAction = async (id: string, work: () => Promise<unknown>) => {
    setBusyId(id)
    setError(null)
    try {
      await work()
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusyId(null)
    }
  }

  const handleInstallRemote = async (e: FormEvent) => {
    e.preventDefault()
    if (!sourceSlug.trim()) return
    setInstallBusy(true)
    setInstallMsg(null)
    setError(null)
    try {
      const res = await api.installPluginRemote({
        source_type: 'git',
        url_or_slug: sourceSlug.trim(),
        ref: sourceRef.trim() || 'main',
        scope: 'project',
        project_id: projectId,
      })
      setInstallMsg(`Installed ${res.plugin.plugin_id} (${res.plugin.status})`)
      setSourceSlug('')
      await load()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setInstallBusy(false)
    }
  }

  const handleUploadZip = async (file: File | undefined) => {
    if (!file) return
    setInstallBusy(true)
    setInstallMsg(null)
    setError(null)
    try {
      const res = await api.installPluginZip(file, { scope: 'project', projectId })
      setInstallMsg(`Uploaded ${res.plugin.plugin_id} (${res.plugin.status})`)
      await load()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setInstallBusy(false)
    }
  }

  if (!catalog) {
    return (
      <div className="p-2 text-xs text-ink-muted" data-testid="skills-catalog">
        {error ? <p className="text-danger">{error}</p> : 'Loading skills catalog…'}
      </div>
    )
  }

  const drafts = catalog.installed_plugins.filter(
    (p) => p.status === 'draft' || Boolean(p.manifest.raw_manifest?.pending_upgrade),
  )
  const activePlugins = catalog.installed_plugins.filter((p) => p.status === 'active')

  return (
    <div className="space-y-4 text-xs" data-testid="skills-catalog">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setSection('active')}
          className={`rounded-full px-3 py-1 font-medium ${
            section === 'active'
              ? 'bg-brand text-white'
              : 'border border-border bg-surface text-ink-muted'
          }`}
        >
          Active Skills ({catalog.builtin_skills.length + activePlugins.length})
        </button>
        <button
          type="button"
          data-testid="skills-tab-drafts"
          onClick={() => setSection('drafts')}
          className={`rounded-full px-3 py-1 font-medium ${
            section === 'drafts'
              ? 'bg-brand text-white'
              : 'border border-border bg-surface text-ink-muted'
          }`}
        >
          Drafts &amp; Learning ({drafts.length})
        </button>
        {canInstall && (
          <button
            type="button"
            data-testid="playbook-builder-open"
            onClick={() => setShowBuilder(true)}
            className="ml-auto rounded-[var(--radius-control)] bg-brand px-3 py-1 font-medium text-white hover:bg-brand-hover"
          >
            + Create Playbook
          </button>
        )}
      </div>
      <p className="text-[11px] text-ink-muted">
        <em>How should Vernier run a repeatable procedure?</em> Build or import <span className="font-mono">agentskills.io</span> &amp; Claude Code Playbooks — type <span className="font-mono">/</span> in the Ask bar to run any active Playbook.
      </p>

      {error && (
        <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
          {error}
        </p>
      )}
      {installMsg && (
        <p role="status" className="rounded-[var(--radius-control)] bg-ok-soft/50 px-3 py-2 text-ok">
          {installMsg}
        </p>
      )}

      {section === 'active' && (
        <div className="space-y-4">
          {canInstall && (
            <form
              onSubmit={(e) => void handleInstallRemote(e)}
              className="space-y-2 rounded-[var(--radius-card)] border border-border bg-surface-subtle/50 p-3"
              data-testid="plugin-install-form"
            >
              <div className="font-semibold text-ink">Install Plugin or Skill</div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                <input
                  aria-label="GitHub repo or HTTPS bundle URL"
                  value={sourceSlug}
                  onChange={(e) => setSourceSlug(e.target.value)}
                  placeholder="owner/repo or https://.../plugin.zip"
                  className="sm:col-span-2 rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 text-ink"
                />
                <input
                  aria-label="Git ref"
                  value={sourceRef}
                  onChange={(e) => setSourceRef(e.target.value)}
                  placeholder="main"
                  className="rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 text-ink"
                />
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="submit"
                  disabled={installBusy || !sourceSlug.trim()}
                  className="rounded-[var(--radius-control)] bg-brand px-3 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
                >
                  {installBusy ? 'Installing…' : 'Install from URL'}
                </button>
                <label className="cursor-pointer rounded-[var(--radius-control)] border border-border bg-surface px-3 py-1.5 font-medium text-ink hover:border-brand">
                  Upload .zip
                  <input
                    type="file"
                    accept=".zip,.tar.gz,.tgz"
                    className="hidden"
                    disabled={installBusy}
                    onChange={(e) => void handleUploadZip(e.target.files?.[0])}
                  />
                </label>
              </div>
            </form>
          )}

          <div className="space-y-2">
            <h4 className="font-semibold text-ink">Installed Active Plugins</h4>
            {activePlugins.length === 0 ? (
              <p className="text-ink-muted">No runtime plugins active in this project yet.</p>
            ) : (
              activePlugins.map((plugin) => (
                <div
                  key={plugin.plugin_id}
                  data-testid={`installed-plugin-${plugin.plugin_id}`}
                  className="space-y-1.5 rounded-[var(--radius-card)] border border-border bg-surface p-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <span className="font-semibold text-ink">{plugin.display_name}</span>{' '}
                      <span className="font-mono text-[10px] text-ink-subtle">
                        v{plugin.active_version} · {plugin.active_sha256.slice(0, 8)}
                      </span>
                    </div>
                    <span className="rounded-full bg-surface-subtle px-2 py-0.5 text-[10px] text-ink-muted">
                      {TIER_LABEL[plugin.trust_tier]}
                    </span>
                  </div>
                  <p className="text-ink-muted">{plugin.manifest.description}</p>
                  <div className="flex flex-wrap gap-2 pt-1">
                    {canManagePlugin(plugin) && (
                      <>
                        <button
                          type="button"
                          disabled={busyId === plugin.plugin_id}
                          onClick={() =>
                            void runAction(plugin.plugin_id, () => api.disablePlugin(plugin.plugin_id))
                          }
                          className="rounded-[var(--radius-control)] border border-border px-2.5 py-1 text-ink hover:border-brand disabled:opacity-50"
                        >
                          Disable
                        </button>
                        <button
                          type="button"
                          disabled={busyId === plugin.plugin_id}
                          onClick={() =>
                            void runAction(plugin.plugin_id, () => api.deletePlugin(plugin.plugin_id))
                          }
                          className="rounded-[var(--radius-control)] border border-danger/40 px-2.5 py-1 text-danger hover:bg-danger-soft/40 disabled:opacity-50"
                        >
                          Delete
                        </button>
                      </>
                    )}
                  </div>
                </div>
              ))
            )}
          </div>

          <div className="space-y-2">
            <h4 className="font-semibold text-ink">Built-in Domain Skills</h4>
            <div className="space-y-1.5">
              {catalog.builtin_skills.map((skill) => (
                <div
                  key={skill.skill_id}
                  className="rounded-[var(--radius-card)] border border-border bg-surface p-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-ink">{skill.name}</span>
                    <span className="rounded-full bg-surface-subtle px-2 py-0.5 text-[10px] text-ink-muted">
                      {skill.origin} · {skill.status}
                    </span>
                  </div>
                  <p className="mt-0.5 text-ink-muted">{skill.description}</p>
                </div>
              ))}
            </div>
          </div>

          {catalog.commands.length > 0 && (
            <div className="space-y-1.5">
              <h4 className="font-semibold text-ink">Slash Commands</h4>
              <div className="flex flex-wrap gap-1.5">
                {catalog.commands.map((cmd) => (
                  <span
                    key={cmd.command_id}
                    className="rounded-full bg-brand-soft px-2 py-0.5 font-mono text-[10px] text-brand"
                  >
                    {cmd.command_id}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {section === 'drafts' && (
        <div className="space-y-2.5" data-testid="skills-drafts-list">
          {drafts.length === 0 ? (
            <p className="text-ink-muted">
              No draft skills or pending upgrades awaiting review.
            </p>
          ) : (
            drafts.map((plugin) => {
              const isOpen = expandedDiff === plugin.plugin_id
              const hasPending = Boolean(plugin.manifest.raw_manifest?.pending_upgrade)
              return (
                <div
                  key={plugin.plugin_id}
                  data-testid={`draft-plugin-${plugin.plugin_id}`}
                  className="space-y-2 rounded-[var(--radius-card)] border border-border bg-surface p-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <span className="font-semibold text-ink">{plugin.display_name}</span>{' '}
                      <span className="rounded-full bg-brand-soft px-2 py-0.5 text-[10px] text-brand">
                        {plugin.source_type === 'learned'
                          ? 'Learned draft'
                          : hasPending
                            ? 'Pending upgrade'
                            : 'Draft'}
                      </span>
                    </div>
                    <span className="text-[10px] text-ink-subtle">
                      {TIER_LABEL[plugin.trust_tier]}
                    </span>
                  </div>
                  <p className="text-ink-muted">{plugin.manifest.description}</p>
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={() => setExpandedDiff(isOpen ? null : plugin.plugin_id)}
                      className="rounded-[var(--radius-control)] border border-border px-2.5 py-1 text-ink hover:border-brand"
                    >
                      {isOpen ? 'Hide Diff' : 'Review Diff'}
                    </button>
                    {canManagePlugin(plugin) && (
                      <button
                        type="button"
                        disabled={busyId === plugin.plugin_id}
                        onClick={() =>
                          void runAction(plugin.plugin_id, () => api.approvePlugin(plugin.plugin_id))
                        }
                        className="rounded-[var(--radius-control)] bg-brand px-2.5 py-1 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
                      >
                        Approve &amp; Hot-Reload
                      </button>
                    )}
                    {canManagePlugin(plugin) && (
                      <button
                        type="button"
                        disabled={busyId === plugin.plugin_id}
                        onClick={() =>
                          void runAction(plugin.plugin_id, () => api.deletePlugin(plugin.plugin_id))
                        }
                        className="rounded-[var(--radius-control)] border border-danger/40 px-2.5 py-1 text-danger hover:bg-danger-soft/40 disabled:opacity-50"
                      >
                        Dismiss
                      </button>
                    )}
                  </div>
                  {isOpen && <SkillDraftDiff pluginId={plugin.plugin_id} projectId={projectId} />}
                </div>
              )
            })
          )}
        </div>
      )}
      {showBuilder && (
        <PlaybookBuilderModal
          projectId={projectId}
          principal={principal}
          onCreated={() => void load()}
          onClose={() => setShowBuilder(false)}
        />
      )}
    </div>
  )
}
