import { useState, type FormEvent } from 'react'

import { api } from '../api/client'
import type { SkillDryRunResponse } from '../api/skillTypes'
import type { AuthMe } from '../api/types'

const TOOL_OPTIONS = [
  { id: 'SQL', label: 'SQL (Read-Only DuckDB)' },
  { id: 'Read', label: 'Read Documents' },
  { id: 'Grep', label: 'Search Text (Grep)' },
  { id: 'WebSearch', label: 'Web Search' },
  { id: 'WebFetch', label: 'Web Fetch' },
  { id: 'Chart', label: 'Create Charts' },
  { id: 'Bash', label: 'Sandbox Python / Bash' },
]

function slugify(raw: string): string {
  return (
    raw
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 64) || 'my-playbook'
  )
}

function buildPreview(
  name: string,
  description: string,
  whenToUse: string,
  stepsText: string,
  tools: string[],
  refName: string,
  scriptName: string,
  hasScript: boolean,
): string {
  const lines = [
    '---',
    `name: ${slugify(name)}`,
    `description: ${description.trim() || 'Describe what this playbook accomplishes.'}`,
  ]
  if (tools.length > 0) lines.push(`allowed-tools: [${tools.join(', ')}]`)
  if (whenToUse.trim()) lines.push(`when-to-use: ${whenToUse.trim()}`)
  lines.push('---', '', `# ${name.trim() || 'New Playbook'}`, '')
  if (whenToUse.trim()) lines.push(`**When to use:** ${whenToUse.trim()}`, '')
  const steps = stepsText
    .split('\n')
    .map((s) => s.trim())
    .filter(Boolean)
  if (steps.length > 0) {
    lines.push('## Procedure', '')
    steps.forEach((s, i) => lines.push(`${i + 1}. ${s}`))
    lines.push('')
  }
  if (refName.trim()) lines.push(`See \`references/${refName.trim()}\` for supporting details.`, '')
  if (hasScript && scriptName.trim()) {
    lines.push('## Helper Script', '', `Execute \`scripts/${scriptName.trim()}\` in the isolated sandbox.`)
  }
  return lines.join('\n')
}

interface Props {
  projectId: string
  principal?: AuthMe | null
  onCreated: () => void
  onClose: () => void
}

/**
 * Guided Visual Playbook Builder (agentskills.io / Claude Code compliant):
 * Tab 1 — Guided Builder + live SKILL.md preview + Test Playbook (dry-run) + Publish
 * Tab 2 — Import External (GitHub URL / .zip drag-and-drop with Tier A/B/C summary)
 */
export function PlaybookBuilderModal({ projectId, principal, onCreated, onClose }: Props) {
  const [tab, setTab] = useState<'guided' | 'import'>('guided')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [whenToUse, setWhenToUse] = useState('')
  const [stepsText, setStepsText] = useState(
    'Query active datasets with read-only SQL.\nCross-check findings against indexed documents.\nMerge charts and citations into the Living Brief.',
  )
  const [tools, setTools] = useState<string[]>(['SQL', 'Read', 'Chart'])
  const [refName, setRefName] = useState('')
  const [refContent, setRefContent] = useState('')
  const [scriptName, setScriptName] = useState('')
  const [scriptContent, setScriptContent] = useState('')
  const [scope, setScope] = useState<'project' | 'global'>('project')
  const [dryRun, setDryRun] = useState<SkillDryRunResponse | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [sourceSlug, setSourceSlug] = useState('')
  const [sourceRef, setSourceRef] = useState('main')

  const isAdmin = principal?.role === 'admin'
  const preview = buildPreview(
    name,
    description,
    whenToUse,
    stepsText,
    tools,
    refName,
    scriptName,
    Boolean(scriptContent.trim()),
  )

  const toggleTool = (id: string) =>
    setTools((prev) => (prev.includes(id) ? prev.filter((t) => t !== id) : [...prev, id]))

  const stepsList = () =>
    stepsText
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean)

  const handleDryRun = async () => {
    if (!name.trim() || !description.trim()) {
      setError('Enter a playbook name and 1-line description before testing.')
      return
    }
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const res = await api.dryRunSkill({
        name: name.trim(),
        description: description.trim(),
        when_to_use: whenToUse.trim(),
        instructions: stepsList(),
        allowed_tools: tools,
        reference_filename: refName.trim() || null,
        reference_content: refContent || null,
        script_filename: scriptName.trim() || null,
        script_content: scriptContent || null,
      })
      setDryRun(res)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const handlePublish = async (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim() || !description.trim()) return
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const res = await api.authorSkill({
        name: name.trim(),
        description: description.trim(),
        when_to_use: whenToUse.trim(),
        instructions: stepsList(),
        allowed_tools: tools,
        reference_filename: refName.trim() || null,
        reference_content: refContent || null,
        script_filename: scriptName.trim() || null,
        script_content: scriptContent || null,
        scope: isAdmin ? scope : 'project',
        project_id: scope === 'project' ? projectId : undefined,
      })
      setNotice(`Published ${res.plugin.plugin_id} (${res.plugin.status})`)
      onCreated()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const handleImportRemote = async (e: FormEvent) => {
    e.preventDefault()
    if (!sourceSlug.trim()) return
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const res = await api.installPluginRemote({
        source_type: 'git',
        url_or_slug: sourceSlug.trim(),
        ref: sourceRef.trim() || 'main',
        scope: isAdmin ? scope : 'project',
        project_id: scope === 'project' ? projectId : undefined,
      })
      setNotice(`Imported ${res.plugin.plugin_id} (${res.plugin.trust_tier} · ${res.plugin.status})`)
      setSourceSlug('')
      onCreated()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const handleImportZip = async (file: File | undefined) => {
    if (!file) return
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const res = await api.installPluginZip(file, {
        scope: isAdmin ? scope : 'project',
        projectId,
      })
      setNotice(`Uploaded ${res.plugin.plugin_id} (${res.plugin.trust_tier} · ${res.plugin.status})`)
      onCreated()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Playbook Builder"
      data-testid="playbook-builder-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4"
    >
      <div className="flex max-h-[90vh] w-full max-w-4xl flex-col overflow-hidden rounded-[var(--radius-card)] border border-border bg-surface shadow-2xl">
        <header className="flex items-center justify-between border-b border-border px-4 py-3">
          <div>
            <h2 className="text-sm font-semibold text-ink">Playbook Builder</h2>
            <p className="text-[11px] text-ink-muted">
              Create reusable step-by-step procedures (100% <span className="font-mono">agentskills.io</span> &amp; Claude Code compliant).
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Playbook Builder"
            className="rounded-full p-1.5 text-ink-muted hover:bg-surface-subtle hover:text-ink"
          >
            ✕
          </button>
        </header>

        <div className="flex gap-2 border-b border-border bg-surface-subtle/40 px-4 py-2 text-xs">
          <button
            type="button"
            data-testid="playbook-tab-guided"
            onClick={() => setTab('guided')}
            className={`rounded-full px-3 py-1 font-medium ${
              tab === 'guided' ? 'bg-brand text-white' : 'border border-border bg-surface text-ink-muted'
            }`}
          >
            Guided Builder
          </button>
          <button
            type="button"
            data-testid="playbook-tab-import"
            onClick={() => setTab('import')}
            className={`rounded-full px-3 py-1 font-medium ${
              tab === 'import' ? 'bg-brand text-white' : 'border border-border bg-surface text-ink-muted'
            }`}
          >
            Import External
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto p-4 text-xs">
          {error && (
            <p role="alert" className="mb-3 rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
              {error}
            </p>
          )}
          {notice && (
            <p role="status" className="mb-3 rounded-[var(--radius-control)] bg-ok-soft px-3 py-2 text-ok">
              {notice}
            </p>
          )}

          {tab === 'guided' ? (
            <form onSubmit={(e) => void handlePublish(e)} className="grid gap-4 lg:grid-cols-2">
              <div className="space-y-3">
                <label className="block space-y-1">
                  <span className="font-medium text-ink">Playbook name</span>
                  <input
                    required
                    data-testid="playbook-name-input"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="e.g. Vendor Duplicate Audit"
                    className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
                  />
                </label>
                <label className="block space-y-1">
                  <span className="font-medium text-ink">1-line trigger description</span>
                  <input
                    required
                    data-testid="playbook-desc-input"
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder="Detect duplicate vendor addresses and single-bid anomalies."
                    className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
                  />
                </label>
                <label className="block space-y-1">
                  <span className="font-medium text-ink">When to use (optional)</span>
                  <input
                    value={whenToUse}
                    onChange={(e) => setWhenToUse(e.target.value)}
                    placeholder="Procurement reviews, quarterly audits, vendor onboarding"
                    className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
                  />
                </label>
                <label className="block space-y-1">
                  <span className="font-medium text-ink">Step-by-step instructions (one per line)</span>
                  <textarea
                    rows={4}
                    value={stepsText}
                    onChange={(e) => setStepsText(e.target.value)}
                    className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
                  />
                </label>
                <fieldset className="space-y-1.5">
                  <legend className="font-medium text-ink">Allowed tools</legend>
                  <div className="flex flex-wrap gap-1.5">
                    {TOOL_OPTIONS.map((opt) => {
                      const active = tools.includes(opt.id)
                      return (
                        <label
                          key={opt.id}
                          className={`cursor-pointer rounded-full border px-2.5 py-1 text-[11px] ${
                            active
                              ? 'border-brand bg-brand-soft font-medium text-brand'
                              : 'border-border bg-surface text-ink-muted'
                          }`}
                        >
                          <input
                            type="checkbox"
                            className="sr-only"
                            checked={active}
                            onChange={() => toggleTool(opt.id)}
                          />
                          {opt.label}
                        </label>
                      )
                    })}
                  </div>
                </fieldset>
                <details className="rounded-[var(--radius-control)] border border-border bg-surface-subtle/40 p-2.5">
                  <summary className="cursor-pointer font-medium text-ink">
                    Optional reference doc or Python helper script (Tier B)
                  </summary>
                  <div className="mt-2 space-y-2">
                    <input
                      value={refName}
                      onChange={(e) => setRefName(e.target.value)}
                      placeholder="Reference filename (e.g. checklist.md)"
                      className="w-full rounded border border-border bg-canvas px-2 py-1 font-mono text-[11px] text-ink"
                    />
                    <textarea
                      rows={2}
                      value={refContent}
                      onChange={(e) => setRefContent(e.target.value)}
                      placeholder="Reference markdown notes…"
                      className="w-full rounded border border-border bg-canvas px-2 py-1 font-mono text-[11px] text-ink"
                    />
                    <input
                      value={scriptName}
                      onChange={(e) => setScriptName(e.target.value)}
                      placeholder="Python script filename (e.g. score.py)"
                      className="w-full rounded border border-border bg-canvas px-2 py-1 font-mono text-[11px] text-ink"
                    />
                    <textarea
                      rows={3}
                      value={scriptContent}
                      onChange={(e) => setScriptContent(e.target.value)}
                      placeholder="def score(x: float) -> float: return x"
                      className="w-full rounded border border-border bg-canvas px-2 py-1 font-mono text-[11px] text-ink"
                    />
                  </div>
                </details>
                {isAdmin && (
                  <label className="flex items-center gap-2 text-ink-muted">
                    <span className="font-medium text-ink">Scope:</span>
                    <select
                      value={scope}
                      onChange={(e) => setScope(e.target.value as 'project' | 'global')}
                      className="rounded border border-border bg-canvas px-2 py-1 text-ink"
                    >
                      <option value="project">This project only</option>
                      <option value="global">Global (org-wide)</option>
                    </select>
                  </label>
                )}
              </div>

              <div className="flex flex-col space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-ink">Live SKILL.md Preview</span>
                  <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-[10px] text-ink-muted">
                    {scriptContent.trim() ? 'Tier B · Sandbox' : 'Tier A · Declarative'}
                  </span>
                </div>
                <pre
                  data-testid="playbook-skill-preview"
                  className="min-h-64 flex-1 overflow-auto rounded-[var(--radius-control)] border border-border bg-canvas p-3 font-mono text-[11px] text-ink"
                >
                  {preview}
                </pre>

                {dryRun && (
                  <div
                    data-testid="playbook-dryrun-result"
                    className={`rounded-[var(--radius-control)] border p-2.5 text-[11px] ${
                      dryRun.ok
                        ? 'border-ok/40 bg-ok-soft/40 text-ok'
                        : 'border-danger/40 bg-danger-soft/40 text-danger'
                    }`}
                  >
                    <div className="font-semibold">
                      {dryRun.ok ? 'Validation passed' : 'Validation failed'} · {dryRun.trust_tier} · ~{dryRun.estimated_tokens} tokens
                      {dryRun.syntax_checked_in !== 'none' ? ` · syntax: ${dryRun.syntax_checked_in}` : ''}
                    </div>
                    {dryRun.errors.map((err) => (
                      <div key={err} className="mt-1">{err}</div>
                    ))}
                    {dryRun.warnings.map((w) => (
                      <div key={w} className="mt-1 text-warn">{w}</div>
                    ))}
                  </div>
                )}

                <div className="flex flex-wrap justify-end gap-2 pt-1">
                  <button
                    type="button"
                    data-testid="playbook-test-button"
                    disabled={busy}
                    onClick={() => void handleDryRun()}
                    className="rounded-[var(--radius-control)] border border-border bg-surface px-3 py-1.5 font-medium text-ink hover:border-brand disabled:opacity-50"
                  >
                    Test Playbook
                  </button>
                  <button
                    type="submit"
                    data-testid="playbook-publish-button"
                    disabled={busy || !name.trim() || !description.trim()}
                    className="rounded-[var(--radius-control)] bg-brand px-4 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
                  >
                    {busy ? 'Saving…' : 'Publish Playbook'}
                  </button>
                </div>
              </div>
            </form>
          ) : (
            <div className="space-y-4">
              <div className="grid gap-2 rounded-[var(--radius-card)] border border-border bg-surface-subtle/50 p-3 text-[11px] text-ink-muted sm:grid-cols-3">
                <div><strong className="text-ink">Tier A · Declarative</strong> — Markdown instructions only (safest).</div>
                <div><strong className="text-ink">Tier B · Sandbox</strong> — Includes scripts/hooks; runs inside isolated zero-secret sandbox after Admin approval.</div>
                <div><strong className="text-ink">Tier C · MCP</strong> — Connects external servers; Admin egress review required.</div>
              </div>
              <form onSubmit={(e) => void handleImportRemote(e)} className="space-y-2.5">
                <div className="grid gap-2 sm:grid-cols-3">
                  <input
                    aria-label="GitHub repo or HTTPS bundle URL"
                    value={sourceSlug}
                    onChange={(e) => setSourceSlug(e.target.value)}
                    placeholder="owner/repo or https://.../plugin.zip"
                    className="rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink sm:col-span-2"
                  />
                  <input
                    aria-label="Git ref"
                    value={sourceRef}
                    onChange={(e) => setSourceRef(e.target.value)}
                    placeholder="main"
                    className="rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
                  />
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="submit"
                    disabled={busy || !sourceSlug.trim()}
                    className="rounded-[var(--radius-control)] bg-brand px-3.5 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
                  >
                    Import from URL
                  </button>
                  <label className="cursor-pointer rounded-[var(--radius-control)] border border-border bg-surface px-3.5 py-1.5 font-medium text-ink hover:border-brand">
                    Upload .zip / .tar.gz
                    <input
                      type="file"
                      accept=".zip,.tar.gz,.tgz"
                      className="hidden"
                      disabled={busy}
                      onChange={(e) => void handleImportZip(e.target.files?.[0])}
                    />
                  </label>
                </div>
              </form>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
