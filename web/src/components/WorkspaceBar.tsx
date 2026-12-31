import { useEffect, useRef, useState } from 'react'

import { apiKey } from '../api/client'
import {
  DEFAULT_PROJECT_ID,
  type AuthMe,
  type BudgetStatus,
  type ProjectPatch,
  type ProjectSummary,
  type WorkspaceStatus,
} from '../api/types'
import type { Theme } from '../lib/useTheme'
import { VernierLogo } from './VernierLogo'

export type Destination = 'workspace' | 'data' | 'actions' | 'settings'

const DESTINATIONS: { id: Destination; label: string }[] = [
  { id: 'workspace', label: 'Workspace' },
  { id: 'data', label: 'Evidence & Data' },
  { id: 'actions', label: 'Monitors & Queue' },
]

interface Props {
  status: WorkspaceStatus | null
  error: string | null
  webBusy: boolean
  onToggleWeb: (enabled: boolean) => void
  onKeySaved: () => void
  projects: ProjectSummary[]
  projectId: string
  creatingProject: boolean
  savingProject: boolean
  projectError: string | null
  onSelectProject: (id: string) => void
  onCreateProject: () => void
  onPatchProject: (id: string, patch: ProjectPatch) => Promise<boolean>
  onOpenExtensions: () => void
  onOpenSettings?: () => void
  onOpenAdmin?: () => void
  principal?: AuthMe | null
  budget?: BudgetStatus | null
  destination: Destination
  onNavigate: (destination: Destination) => void
  pendingApprovals: number
  theme: Theme
  onToggleTheme: () => void
}

/** Calm single-row Vernier header with strictly 3 destinations: Workspace, Data, Actions. */
export function WorkspaceBar({
  status,
  error,
  webBusy,
  onToggleWeb,
  onKeySaved,
  projects,
  projectId,
  creatingProject,
  savingProject,
  projectError,
  onSelectProject,
  onCreateProject,
  onPatchProject,
  onOpenExtensions,
  onOpenSettings,
  onOpenAdmin,
  principal = null,
  budget = null,
  destination,
  onNavigate,
  pendingApprovals,
  theme,
  onToggleTheme,
}: Props) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [key, setKey] = useState(apiKey.get)
  const [renamingDraft, setRenamingDraft] = useState<{ projectId: string; value: string } | null>(null)
  const renaming = renamingDraft?.projectId === projectId ? renamingDraft.value : null
  const setRenaming = (value: string | null) =>
    setRenamingDraft(value === null ? null : { projectId, value })
  const menuRef = useRef<HTMLDivElement>(null)
  const project = projects.find((p) => p.id === projectId)
  const isAdmin = principal?.role === 'admin'
  const showApiKeyInput = principal === null || isAdmin
  const web = status?.settings.web_search_enabled ?? false
  const webHint = !status
    ? ''
    : !status.web_search_configured
      ? 'No search provider configured (set WEB_SEARCH_PROVIDER); only pasted URLs can be fetched.'
      : web
        ? `Searches ${status.web_search_provider} with minimized public queries.`
        : 'Off: uses project sources and enabled knowledge only.'

  useEffect(() => {
    if (!menuOpen) return
    const onDocClick = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuOpen(false)
    }
    document.addEventListener('mousedown', onDocClick)
    window.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDocClick)
      window.removeEventListener('keydown', onKey)
    }
  }, [menuOpen])

  return (
    <header className="sticky top-0 z-30 flex h-14 shrink-0 items-center gap-3 border-b border-border bg-surface px-4">
      <button
        type="button"
        className="shrink-0 rounded-md focus:outline-none focus-visible:ring-2 focus-visible:ring-brand"
        onClick={() => onNavigate('workspace')}
        aria-label="Vernier Workspace"
      >
        <VernierLogo size={24} showWordmark />
      </button>

      {/* Strictly 3 top-level destinations */}
      <nav
        aria-label="Primary"
        data-testid="primary-nav"
        className="ml-2 hidden items-center gap-1 rounded-[var(--radius-control)] bg-surface-subtle p-0.5 md:flex"
      >
        {DESTINATIONS.map((item) => {
          const active = destination === item.id
          const badge = item.id === 'actions' ? pendingApprovals : 0
          return (
            <button
              key={item.id}
              type="button"
              data-testid={`nav-tab-${item.id}`}
              aria-current={active ? 'page' : undefined}
              onClick={() => onNavigate(item.id)}
              className={`inline-flex items-center gap-1.5 rounded-[calc(var(--radius-control)-2px)] px-3 py-1 text-sm font-medium transition-colors ${
                active ? 'bg-surface text-ink shadow-xs' : 'text-ink-muted hover:text-ink'
              }`}
            >
              <span>{item.label}</span>
              {badge > 0 && (
                <span
                  data-testid="nav-tab-badge-actions"
                  className="rounded-full bg-accent-soft px-1.5 text-[11px] leading-4 font-semibold text-accent"
                >
                  {badge}
                </span>
              )}
            </button>
          )
        })}
      </nav>

      <div className="ml-auto flex min-w-0 items-center gap-2 text-xs">
        {(error || projectError) && (
          <span role="alert" className="hidden max-w-44 truncate text-danger sm:inline" title={error ?? projectError ?? undefined}>
            {error ?? projectError}
          </span>
        )}

        {budget && (budget.warn || budget.exceeded) && (
          <span
            data-testid="budget-warning-pill"
            className={`hidden shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold sm:inline ${
              budget.exceeded ? 'bg-danger-soft text-danger' : 'bg-warn-soft text-warn'
            }`}
            title={`${budget.tokens_used.toLocaleString()} / ${budget.monthly_token_budget.toLocaleString()} tokens (${budget.month})`}
          >
            {budget.exceeded ? 'Budget reached' : `${Math.round(budget.percent_used)}% budget`}
          </span>
        )}

        <label className="sr-only" htmlFor="vernier-project-select">
          Project
        </label>
        <select
          id="vernier-project-select"
          aria-label="Project"
          className="h-8 min-w-0 max-w-44 truncate rounded-[var(--radius-control)] border border-border bg-canvas px-2 text-xs font-medium text-ink focus:border-brand focus:outline-none max-sm:max-w-32"
          value={projectId}
          data-testid="project-select"
          onChange={(e) => onSelectProject(e.target.value)}
        >
          {!project && (
            <option value={projectId}>
              {projectId === DEFAULT_PROJECT_ID ? 'Default Workspace' : 'Current project'}
            </option>
          )}
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>

        <button
          type="button"
          className="h-8 shrink-0 rounded-[var(--radius-control)] border border-border bg-surface px-2.5 text-xs font-medium text-ink hover:bg-surface-subtle disabled:opacity-50"
          data-testid="new-project"
          disabled={creatingProject}
          onClick={onCreateProject}
          title="Create a new project"
        >
          {creatingProject ? '…' : '+ New'}
        </button>

        {/* Subtle Playbooks & Packs plug icon button (keeps strictly 3 tabs in primary-nav) */}
        <button
          type="button"
          aria-label="Playbooks & Packs"
          title="Playbooks & Packs"
          data-testid="extensions-open"
          onClick={onOpenExtensions}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-border bg-surface text-ink-muted hover:border-brand hover:bg-surface-subtle hover:text-brand"
        >
          <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden>
            <path
              d="M6 2.5v3M10 2.5v3M4 5.5h8v2a4 4 0 0 1-8 0v-2ZM8 11.5v2.5"
              stroke="currentColor"
              strokeWidth="1.4"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </button>

        {onOpenSettings && (
          <button
            type="button"
            aria-label="Settings"
            title="Settings"
            data-testid="settings-workspace-open"
            onClick={onOpenSettings}
            className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-[var(--radius-control)] border transition-colors ${
              destination === 'settings'
                ? 'border-brand bg-brand-soft text-brand'
                : 'border-border bg-surface text-ink-muted hover:border-brand hover:bg-surface-subtle hover:text-brand'
            }`}
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <circle cx="12" cy="12" r="3" />
              <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z" />
            </svg>
          </button>
        )}

        {/* Subtle theme + settings/profile menu */}
        <div className="relative" ref={menuRef}>
          <button
            type="button"
            aria-label="Settings and profile"
            aria-expanded={menuOpen}
            aria-haspopup="menu"
            data-testid="settings-menu-button"
            onClick={() => setMenuOpen((o) => !o)}
            className="flex h-8 w-8 items-center justify-center rounded-[var(--radius-control)] border border-border bg-surface text-ink-muted hover:bg-surface-subtle hover:text-ink"
          >
            <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden>
              <circle cx="8" cy="3.5" r="1.25" fill="currentColor" />
              <circle cx="8" cy="8" r="1.25" fill="currentColor" />
              <circle cx="8" cy="12.5" r="1.25" fill="currentColor" />
            </svg>
          </button>

          {menuOpen && (
            <div
              role="menu"
              data-testid="settings-menu"
              className="absolute right-0 mt-2 w-72 space-y-3 rounded-[var(--radius-card)] border border-border bg-surface p-3 text-xs shadow-lg"
            >
              {(error || projectError) && (
                <p role="alert" className="rounded bg-danger-soft px-2 py-1 text-danger [overflow-wrap:anywhere]">
                  {error ?? projectError}
                </p>
              )}

              {status && isAdmin && (
                <div className="border-b border-border pb-2 text-ink-subtle" data-testid="admin-model-info">
                  <div className="font-medium text-ink-muted">Precision Visual Intelligence</div>
                  <div className="mt-0.5 font-mono text-[11px]">
                    {status.llm_provider}/{status.llm_model}
                    {status.mcp_enabled ? ' · MCP' : ''}
                  </div>
                </div>
              )}

              {principal && (
                <div className="flex items-center justify-between border-b border-border pb-2 text-[11px] text-ink-muted" data-testid="user-role-badge">
                  <span className="truncate">{principal.email ?? principal.user_id}</span>
                  <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-medium capitalize text-ink">
                    {principal.role}
                  </span>
                </div>
              )}

              {project && (
                <div className="space-y-2 border-b border-border pb-2">
                  {renaming === null ? (
                    <button
                      type="button"
                      data-testid="rename-project"
                      disabled={savingProject}
                      onClick={() => setRenaming(project.name)}
                      className="text-left font-medium text-brand hover:underline disabled:opacity-50"
                    >
                      Rename project
                    </button>
                  ) : (
                    <form
                      className="flex flex-wrap items-center gap-1.5"
                      onSubmit={async (e) => {
                        e.preventDefault()
                        if (renaming.trim() && (await onPatchProject(project.id, { name: renaming.trim() }))) {
                          setRenaming(null)
                        }
                      }}
                    >
                      <input
                        aria-label="Project name"
                        autoFocus
                        className="min-w-0 flex-1 rounded-[var(--radius-control)] border border-border-strong bg-canvas px-2 py-1 text-ink"
                        value={renaming}
                        maxLength={200}
                        disabled={savingProject}
                        onChange={(e) => setRenaming(e.target.value)}
                      />
                      <button
                        className="rounded-[var(--radius-control)] bg-brand px-2 py-1 font-medium text-white disabled:opacity-50"
                        disabled={savingProject || !renaming.trim()}
                      >
                        Save name
                      </button>
                      <button
                        type="button"
                        className="text-ink-subtle hover:text-ink"
                        disabled={savingProject}
                        onClick={() => setRenaming(null)}
                      >
                        Cancel
                      </button>
                    </form>
                  )}

                  <label className="flex cursor-pointer items-center gap-2 text-ink-muted">
                    <input
                      type="checkbox"
                      checked={project.include_global_knowledge}
                      disabled={savingProject}
                      data-testid="include-global-knowledge"
                      className="accent-brand"
                      onChange={(e) =>
                        void onPatchProject(project.id, { include_global_knowledge: e.target.checked })
                      }
                    />
                    Include Global Knowledge
                  </label>
                </div>
              )}

              <div className="space-y-2 border-b border-border pb-2">
                {isAdmin ? (
                  <label className="flex cursor-pointer items-start gap-2 text-ink-muted" title={webHint}>
                    <input
                      type="checkbox"
                      checked={web}
                      disabled={!status || webBusy}
                      data-testid="web-toggle"
                      className="mt-0.5 accent-brand"
                      onChange={(e) => onToggleWeb(e.target.checked)}
                    />
                    <span>
                      Allow public web search
                      {status && web && !status.web_search_effective && (
                        <span className="ml-1 text-warn">(no provider)</span>
                      )}
                      {webHint && <span className="block text-[11px] text-ink-subtle">{webHint}</span>}
                    </span>
                  </label>
                ) : (
                  <div className="flex items-center justify-between text-ink-muted" data-testid="web-policy-readonly">
                    <span>Public web search</span>
                    <span className="rounded-full bg-surface-subtle px-2 py-0.5 text-[10px] font-medium text-ink-subtle">
                      {web ? 'Enabled by Admin' : 'Managed by Admin'}
                    </span>
                  </div>
                )}

                <button
                  type="button"
                  data-testid="theme-toggle"
                  onClick={onToggleTheme}
                  className="flex w-full items-center justify-between rounded-[var(--radius-control)] border border-border bg-surface-subtle px-2.5 py-1.5 text-ink hover:border-border-strong"
                >
                  <span>Appearance</span>
                  <span className="font-medium capitalize text-ink-muted">{theme}</span>
                </button>
              </div>

              {isAdmin && onOpenAdmin && (
                <div className="space-y-1.5 border-b border-border pb-2" data-testid="settings-admin-section">
                  <div className="text-[11px] font-semibold text-ink-subtle">Admin</div>
                  <button
                    type="button"
                    data-testid="admin-panel-open"
                    onClick={() => {
                      setMenuOpen(false)
                      onOpenAdmin()
                    }}
                    className="flex w-full items-center justify-between rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1.5 text-left font-medium text-ink hover:border-brand hover:text-brand"
                  >
                    <span>Users, Budgets &amp; Audit Log</span>
                    <span aria-hidden>→</span>
                  </button>
                </div>
              )}

              {showApiKeyInput && (
                <form
                  className="space-y-1.5"
                  onSubmit={(e) => {
                    e.preventDefault()
                    apiKey.set(key)
                    setMenuOpen(false)
                    onKeySaved()
                  }}
                >
                  <label className="block text-[11px] font-medium text-ink-subtle" htmlFor="vernier-api-key">
                    API key (optional)
                  </label>
                  <div className="flex gap-1.5">
                    <input
                      id="vernier-api-key"
                      type="password"
                      className="min-w-0 flex-1 rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1 text-ink"
                      value={key}
                      onChange={(e) => setKey(e.target.value)}
                      placeholder="OMNI_API_KEY"
                    />
                    <button className="rounded-[var(--radius-control)] bg-brand px-2.5 py-1 font-medium text-white hover:bg-brand-hover">
                      Save
                    </button>
                  </div>
                </form>
              )}
            </div>
          )}
        </div>
      </div>
    </header>
  )
}
