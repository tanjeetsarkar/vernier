import { useState } from 'react'

import { apiKey } from '../api/client'
import type { WorkspaceStatus } from '../api/types'

interface Props {
  status: WorkspaceStatus | null
  error: string | null
  onToggleWeb: (enabled: boolean) => void
  onKeySaved: () => void
}

/** Header: model in use, the public-web opt-in (explicit, explained), and an optional API key. */
export function WorkspaceBar({ status, error, onToggleWeb, onKeySaved }: Props) {
  const [key, setKey] = useState(apiKey.get())
  const [showKey, setShowKey] = useState(false)
  const web = status?.settings.web_search_enabled ?? false
  const webHint = !status
    ? ''
    : !status.web_search_configured
      ? 'No search provider configured (set WEB_SEARCH_PROVIDER); only URLs you paste can be fetched.'
      : web
        ? `Questions about the outside world may search ${status.web_search_provider} with a minimized query (dataset and column names removed).`
        : 'Off: the app only looks at your workspace data and documents.'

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
          disabled={!status}
          data-testid="web-toggle"
          onChange={(e) => onToggleWeb(e.target.checked)}
        />
        Allow public web search
        {status && web && !status.web_search_effective && <span className="text-amber-600">(no provider)</span>}
      </label>
      <span className="hidden max-w-md truncate text-[11px] text-slate-400 lg:inline">{webHint}</span>
      <div className="ml-auto flex items-center gap-2 text-xs">
        {error && <span className="text-rose-600">{error}</span>}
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
            <input type="password" className="rounded border border-slate-300 px-2 py-0.5" value={key} onChange={(e) => setKey(e.target.value)} placeholder="OMNI_API_KEY" />
            <button className="rounded bg-slate-800 px-2 text-white">Save</button>
          </form>
        )}
      </div>
    </header>
  )
}
