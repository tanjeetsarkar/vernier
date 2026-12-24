import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { SemanticEntry, SemanticKind } from '../api/types'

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

const emptyDraft = (): Draft => ({
  kind: 'metric',
  name: '',
  description: '',
  dataset_name: '',
  sql_expression: '',
  synonyms: '',
})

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

/** Project business definitions (metrics, glossary terms, endorsed queries) grounding the harness. */
export function SemanticPanel({
  projectId,
  refreshKey,
  onChanged,
}: {
  projectId: string
  refreshKey: number
  onChanged: () => void
}) {
  const [entries, setEntries] = useState<SemanticEntry[]>([])
  const [editing, setEditing] = useState<string | 'new' | null>(null)
  const [draft, setDraft] = useState<Draft>(emptyDraft)
  const [mutationError, setMutationError] = useState<string | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const error = mutationError ?? loadError

  useEffect(() => {
    let live = true
    api.semantic(projectId).then(
      (result) => {
        if (!live) return
        setEntries(result)
        setLoadError(null)
      },
      (e: unknown) => {
        if (live) setLoadError(String(e))
      },
    )
    return () => {
      live = false
    }
  }, [projectId, refreshKey])

  const act = async (work: () => Promise<unknown>) => {
    setMutationError(null)
    try {
      await work()
      setEditing(null)
      onChanged()
    } catch (e) {
      setMutationError(e instanceof Error ? e.message : String(e))
    }
  }

  const save = () =>
    act(() =>
      editing === 'new'
        ? api.createSemantic(fromDraft(draft), projectId)
        : api.updateSemantic(editing ?? '', fromDraft(draft), projectId),
    )

  const field = (key: keyof Draft, placeholder: string, multiline = false) => {
    const props = {
      className:
        'w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-xs text-ink placeholder:text-ink-subtle focus:border-brand focus:outline-none',
      placeholder,
      value: draft[key],
      'aria-label': placeholder,
      onChange: (e: { target: { value: string } }) => setDraft({ ...draft, [key]: e.target.value }),
    }
    return multiline ? <textarea rows={2} {...props} /> : <input {...props} />
  }

  const form = (
    <form
      className="space-y-2 rounded-[var(--radius-card)] border border-brand/30 bg-brand-soft/20 p-3"
      data-testid="semantic-form"
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      <select
        className="rounded-[var(--radius-control)] border border-border bg-surface px-2 py-1 text-xs text-ink"
        value={draft.kind}
        aria-label="Kind"
        onChange={(e) => setDraft({ ...draft, kind: e.target.value as SemanticKind })}
      >
        {Object.entries(KIND_LABEL).map(([k, label]) => (
          <option key={k} value={k}>
            {label}
          </option>
        ))}
      </select>
      {field('name', 'Name (e.g. net_revenue)')}
      {field('description', 'What it means', true)}
      {field('dataset_name', 'Dataset (optional)')}
      {field('sql_expression', 'SQL expression or query (optional)', true)}
      {field('synonyms', 'Synonyms, comma-separated')}
      <div className="flex items-center gap-2 pt-1">
        <button
          className="rounded-[var(--radius-control)] bg-brand px-3 py-1 text-xs font-medium text-white hover:bg-brand-hover disabled:opacity-50"
          disabled={!draft.name.trim() || !draft.description.trim()}
        >
          Save
        </button>
        <button type="button" className="text-xs text-ink-muted hover:text-ink" onClick={() => setEditing(null)}>
          Cancel
        </button>
      </div>
    </form>
  )

  return (
    <section className="space-y-3" data-testid="semantic-panel">
      <div className="flex items-center">
        <h2 className="text-sm font-semibold text-ink">Metrics &amp; Rules ({entries.length})</h2>
        <button
          type="button"
          className="ml-auto rounded-[var(--radius-control)] border border-border bg-surface px-2.5 py-1 text-xs font-medium text-brand hover:border-brand"
          onClick={() => {
            setDraft(emptyDraft())
            setEditing('new')
          }}
        >
          + New
        </button>
      </div>
      <p className="text-xs text-ink-muted">
        Endorsed entries serve as this project&apos;s agreed definitions during analysis.
      </p>
      {error && (
        <p className="rounded-[var(--radius-control)] bg-danger-soft px-2.5 py-1.5 text-xs text-danger" data-testid="semantic-error">
          {error}
        </p>
      )}
      {editing === 'new' && form}
      <ul className="space-y-2" data-testid="semantic-list">
        {entries.map((e) =>
          editing === e.id ? (
            <li key={e.id}>{form}</li>
          ) : (
            <li
              key={e.id}
              className="rounded-[var(--radius-card)] border border-border bg-surface px-3 py-2 text-xs"
              data-testid="semantic-entry"
            >
              <div className="flex items-center gap-2">
                <span className="min-w-0 truncate font-mono font-medium text-ink" title={e.name}>
                  {e.name}
                </span>
                <span className="shrink-0 rounded bg-surface-subtle px-1.5 py-0.5 text-[10px] text-ink-subtle">
                  {KIND_LABEL[e.kind]}
                </span>
                <label className="ml-auto flex shrink-0 items-center gap-1 text-[11px] text-ink-muted">
                  <input
                    type="checkbox"
                    checked={e.endorsed}
                    className="accent-brand"
                    aria-label={`Endorse ${e.name}`}
                    onChange={() => void act(() => api.updateSemantic(e.id, { endorsed: !e.endorsed }, projectId))}
                  />
                  endorsed
                </label>
              </div>
              <p className="mt-1 line-clamp-3 text-ink-muted">{e.description}</p>
              {e.sql_expression && (
                <code className="mt-1 block truncate rounded bg-surface-subtle px-2 py-1 font-mono text-[11px] text-ink-muted" title={e.sql_expression}>
                  {e.sql_expression}
                </code>
              )}
              <div className="mt-1.5 flex gap-3 text-[11px]">
                <button
                  type="button"
                  className="font-medium text-brand hover:underline"
                  onClick={() => {
                    setDraft(toDraft(e))
                    setEditing(e.id)
                  }}
                >
                  Edit
                </button>
                <button
                  type="button"
                  className="font-medium text-danger hover:underline"
                  onClick={() => void act(() => api.deleteSemantic(e.id, projectId))}
                >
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
