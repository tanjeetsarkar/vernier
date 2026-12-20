import { useState } from 'react'

import { apiKey } from '../api/client'
import { DEFAULT_PROJECT_ID, type ProjectPatch, type ProjectSummary, type WorkspaceStatus } from '../api/types'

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
  onOpenLearning: () => void
}

function ProjectControls({ project, saving, patch }: {
  project: ProjectSummary
  saving: boolean
  patch: (id: string, change: ProjectPatch) => Promise<boolean>
}) {
  const [name, setName] = useState<string | null>(null)
  return (
    <>
      {name === null ? (
        <button type="button" data-testid="rename-project" className="text-sky-700 disabled:opacity-50" disabled={saving} onClick={() => setName(project.name)}>
          Rename
        </button>
      ) : (
        <form
          className="flex max-w-full items-center gap-2"
          onSubmit={async (e) => {
            e.preventDefault()
            if (name.trim() && await patch(project.id, { name: name.trim() })) setName(null)
          }}
          onKeyDown={(e) => { if (e.key === 'Escape' && !saving) setName(null) }}
        >
          <input
            aria-label="Project name"
            autoFocus
            className="w-36 min-w-0 rounded border border-slate-300 px-2 py-1"
            value={name}
            maxLength={200}
            disabled={saving}
            onChange={(e) => setName(e.target.value)}
          />
          <button className="text-sky-700 disabled:opacity-50" disabled={saving || !name.trim()}>Save name</button>
          <button type="button" className="text-slate-500" disabled={saving} onClick={() => setName(null)}>Cancel</button>
        </form>
      )}
      <label className="flex items-center gap-2 text-slate-600" title="Use endorsed Global Knowledge, not data from other projects.">
        <input
          type="checkbox"
          checked={project.include_global_knowledge}
          disabled={saving}
          data-testid="include-global-knowledge"
          onChange={(e) => void patch(project.id, { include_global_knowledge: e.target.checked })}
        />
        Include Global Knowledge
      </label>
    </>
  )
}

/** Header: model in use, the public-web opt-in (explicit, explained), and an optional API key. */
export function WorkspaceBar({
  status, error, webBusy, onToggleWeb, onKeySaved, projects, projectId, creatingProject, savingProject,
  projectError, onSelectProject, onCreateProject, onPatchProject, onOpenLearning,
}: Props) {
  const [key, setKey] = useState(apiKey.get)
  const [showKey, setShowKey] = useState(false)
  const project = projects.find((p) => p.id === projectId)
  const web = status?.settings.web_search_enabled ?? false
  const webHint = !status
    ? ''
    : !status.web_search_configured
      ? 'No search provider configured (set WEB_SEARCH_PROVIDER); only URLs you paste can be fetched.'
      : web
        ? `Questions about the outside world may search ${status.web_search_provider} with a minimized query (dataset and column names removed).`
        : 'Off: the app only looks at your project sources and enabled knowledge.'

  return (
    <header className="flex flex-wrap items-center gap-x-6 gap-y-2 border-b border-slate-200 bg-white px-4 py-2">
      <div className="flex items-baseline gap-2">
        <span className="text-lg font-bold text-slate-900">Omni-BI</span>
        <span className="text-xs text-slate-400">hybrid BI workbench</span>
      </div>
      {status && (
        <span className="text-xs text-slate-500">
          Model: <span className="font-mono">{status.llm_provider}/{status.llm_model}</span>
          {status.mcp_enabled && <span className="ml-2">· MCP bridge on</span>}
        </span>
      )}
      <label className="flex items-center gap-2 text-xs text-slate-600" title={webHint}>
        <input
          type="checkbox"
          checked={web}
          disabled={!status || webBusy}
          data-testid="web-toggle"
          onChange={(e) => onToggleWeb(e.target.checked)}
        />
        Allow public web search
        {status && web && !status.web_search_effective && <span className="text-amber-600">(no provider)</span>}
      </label>
      <span className="hidden max-w-md truncate text-[11px] text-slate-400 lg:inline">{webHint}</span>
      <div className="ml-auto flex min-w-0 flex-wrap items-center gap-2 text-xs">
        {error && <span role="alert" className="break-all text-rose-600">{error}</span>}
        <button type="button" className="text-slate-400 hover:text-slate-600" onClick={() => setShowKey(!showKey)}>
          🔑 API key
        </button>
        {showKey && (
          <form
            className="flex gap-1"
            onSubmit={(e) => {
              e.preventDefault()
              apiKey.set(key)
              setShowKey(false)
              onKeySaved()
            }}
          >
            <input type="password" className="min-w-0 rounded border border-slate-300 px-2 py-0.5" value={key} onChange={(e) => setKey(e.target.value)} placeholder="OMNI_API_KEY" />
            <button className="rounded bg-slate-800 px-2 text-white">Save</button>
          </form>
        )}
      </div>
      <div className="flex w-full min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs">
        <label className="flex min-w-0 max-w-full items-center gap-2 font-medium text-slate-700">
          Project
          <select
            className="min-w-0 max-w-52 truncate rounded border border-slate-300 bg-white px-2 py-1"
            value={projectId}
            data-testid="project-select"
            onChange={(e) => onSelectProject(e.target.value)}
          >
            {!project && <option value={projectId}>{projectId === DEFAULT_PROJECT_ID ? 'Default Workspace' : 'Current project'}</option>}
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <button
          type="button"
          className="rounded bg-slate-800 px-2 py-1 text-white disabled:opacity-50"
          data-testid="new-project"
          disabled={creatingProject}
          onClick={onCreateProject}
        >
          {creatingProject ? 'Creating…' : 'New Project'}
        </button>
        <button
          type="button"
          className="rounded-full border border-sky-200 bg-sky-50 px-2.5 py-1 font-medium text-sky-800 hover:bg-sky-100"
          data-testid="learning-open"
          aria-haspopup="dialog"
          onClick={onOpenLearning}
        >
          Learning
        </button>
        {project && <ProjectControls key={projectId} project={project} saving={savingProject} patch={onPatchProject} />}
        {projectError && <span role="alert" className="break-all text-rose-600">{projectError}</span>}
      </div>
    </header>
  )
}
