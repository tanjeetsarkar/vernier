import { useCallback, useEffect, useState } from 'react'

import { api } from '../api/client'
import type { SemanticEntry, SemanticKind } from '../api/types'

/** Window event fired when entries change outside this panel (e.g. a run was endorsed). */
export const SEMANTIC_CHANGED = 'omni-bi:semantic-changed'

const KIND_LABEL: Record<SemanticKind, string> = {
  metric: 'Metric',
  glossary: 'Glossary',
  endorsed_query: 'Endorsed query',
}

interface Draft {
  kind: SemanticKind
  name: string
  description: string
  dataset_name: string
  sql_expression: string
  synonyms: string
}

const emptyDraft = (): Draft => ({ kind: 'metric', name: '', description: '', dataset_name: '', sql_expression: '', synonyms: '' })

const toDraft = (e: SemanticEntry): Draft => ({
  kind: e.kind,
  name: e.name,
  description: e.description,
  dataset_name: e.dataset_name ?? '',
  sql_expression: e.sql_expression ?? '',
  synonyms: e.synonyms.join(', '),
})

const fromDraft = (d: Draft) => ({
  kind: d.kind,
  name: d.name.trim(),
  description: d.description.trim(),
  dataset_name: d.dataset_name.trim() || null,
  sql_expression: d.sql_expression.trim() || null,
  synonyms: d.synonyms.split(',').map((s) => s.trim()).filter(Boolean),
})

/** Workspace business definitions (metrics, glossary terms, endorsed queries) that ground the harness. */
export function SemanticPanel({ refreshKey = 0 }: { refreshKey?: number }) {
  const [entries, setEntries] = useState<SemanticEntry[]>([])
  const [editing, setEditing] = useState<string | 'new' | null>(null)
  const [draft, setDraft] = useState<Draft>(emptyDraft)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(() => {
    api.semantic().then(setEntries, (e: unknown) => setError(e instanceof Error ? e.message : String(e)))
  }, [])

  useEffect(load, [load, refreshKey])

  const act = async (work: () => Promise<unknown>) => {
    setError(null)
    try {
      await work()
      setEditing(null)
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  const save = () =>
    act(() => (editing === 'new' ? api.createSemantic(fromDraft(draft)) : api.updateSemantic(editing ?? '', fromDraft(draft))))

  const field = (key: keyof Draft, placeholder: string, multiline = false) => {
    const props = {
      className: 'w-full rounded border border-slate-300 px-2 py-1 text-xs',
      placeholder,
      value: draft[key],
      'aria-label': placeholder,
      onChange: (e: { target: { value: string } }) => setDraft({ ...draft, [key]: e.target.value }),
    }
    return multiline ? <textarea rows={2} {...props} /> : <input {...props} />
  }

  const form = (
    <form
      className="space-y-1 rounded border border-sky-200 bg-sky-50/50 p-2"
      data-testid="semantic-form"
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      <select
        className="rounded border border-slate-300 px-1 text-xs"
        value={draft.kind}
        aria-label="Kind"
        onChange={(e) => setDraft({ ...draft, kind: e.target.value as SemanticKind })}
      >
        {Object.entries(KIND_LABEL).map(([k, label]) => (
          <option key={k} value={k}>{label}</option>
        ))}
      </select>
      {field('name', 'Name (e.g. net_revenue)')}
      {field('description', 'What it means', true)}
      {field('dataset_name', 'Dataset (optional)')}
      {field('sql_expression', 'SQL expression or query (optional)', true)}
      {field('synonyms', 'Synonyms, comma-separated')}
      <div className="flex gap-2">
        <button className="rounded bg-slate-800 px-2 py-0.5 text-xs text-white disabled:opacity-50" disabled={!draft.name.trim() || !draft.description.trim()}>
          Save
        </button>
        <button type="button" className="text-xs text-slate-500" onClick={() => setEditing(null)}>Cancel</button>
      </div>
    </form>
  )

  return (
    <section className="space-y-2" data-testid="semantic-panel">
      <div className="flex items-center">
        <h2 className="text-sm font-semibold text-slate-700">Glossary &amp; Metrics ({entries.length})</h2>
        <button
          type="button"
          className="ml-auto text-xs text-sky-700 hover:underline"
          onClick={() => {
            setDraft(emptyDraft())
            setEditing('new')
          }}
        >
          + New
        </button>
      </div>
      <p className="text-[11px] text-slate-500">Endorsed entries are given to the assistant as the workspace's agreed definitions.</p>
      {error && <p className="text-xs text-rose-600" data-testid="semantic-error">{error}</p>}
      {editing === 'new' && form}
      <ul className="space-y-1" data-testid="semantic-list">
        {entries.map((e) =>
          editing === e.id ? (
            <li key={e.id}>{form}</li>
          ) : (
            <li key={e.id} className="rounded border border-slate-200 bg-white px-2 py-1 text-xs" data-testid="semantic-entry">
              <div className="flex items-center gap-1">
                <span className="min-w-0 truncate font-mono font-medium text-slate-800" title={e.name}>{e.name}</span>
                <span className="shrink-0 rounded bg-slate-100 px-1 text-[10px] text-slate-500">{KIND_LABEL[e.kind]}</span>
                <label className="ml-auto flex shrink-0 items-center gap-1 text-[10px] text-slate-500" title="Endorsed entries are used by the assistant">
                  <input
                    type="checkbox"
                    checked={e.endorsed}
                    aria-label={`Endorse ${e.name}`}
                    onChange={() => void act(() => api.updateSemantic(e.id, { endorsed: !e.endorsed }))}
                  />
                  endorsed
                </label>
              </div>
              <p className="line-clamp-3 text-slate-600">{e.description}</p>
              {e.sql_expression && <code className="block truncate text-[10px] text-slate-500" title={e.sql_expression}>{e.sql_expression}</code>}
              <div className="mt-0.5 flex gap-2 text-[10px]">
                <button
                  type="button"
                  className="text-sky-700 hover:underline"
                  onClick={() => {
                    setDraft(toDraft(e))
                    setEditing(e.id)
                  }}
                >
                  Edit
                </button>
                <button type="button" className="text-rose-600 hover:underline" onClick={() => void act(() => api.deleteSemantic(e.id))}>
                  Delete
                </button>
              </div>
            </li>
          ),
        )}
      </ul>
    </section>
  )
}
