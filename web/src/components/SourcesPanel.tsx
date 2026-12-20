import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { Dataset, DocumentSummary } from '../api/types'
import { SEMANTIC_CHANGED, SemanticPanel } from './SemanticPanel'

interface Props {
  datasets: Dataset[]
  documents: DocumentSummary[]
  onChanged: () => void
}

/** Bring data into the workspace (upload or URL) and inspect what the harness can search. */
export function SourcesPanel({ datasets, documents, onChanged }: Props) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null)
  const [url, setUrl] = useState('')
  const [urlKind, setUrlKind] = useState<'web_url' | 'rss_news'>('web_url')
  const [open, setOpen] = useState<string | null>(null)
  const [tab, setTab] = useState<'sources' | 'semantic'>('sources')
  const [semanticKey, setSemanticKey] = useState(0)

  useEffect(() => {
    const bump = () => setSemanticKey((k) => k + 1)
    window.addEventListener(SEMANTIC_CHANGED, bump)
    return () => window.removeEventListener(SEMANTIC_CHANGED, bump)
  }, [])

  const run = async (work: () => Promise<{ documents: unknown[]; datasets: unknown[]; skipped_duplicates: number; warnings: string[] }>) => {
    setBusy(true)
    setMessage(null)
    try {
      const r = await work()
      const parts = [
        r.datasets.length && `${r.datasets.length} dataset(s)`,
        r.documents.length && `${r.documents.length} document(s)`,
        r.skipped_duplicates && `${r.skipped_duplicates} duplicate(s) skipped`,
      ].filter(Boolean)
      setMessage({ ok: true, text: `Added ${parts.join(', ') || 'nothing new'}${r.warnings.length ? ` — ${r.warnings.join('; ')}` : ''}` })
      onChanged()
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally {
      setBusy(false)
    }
  }

  const upload = (file: File) => {
    const feed = /\.(xml|rss|atom)$/i.test(file.name)
    void run(() => api.upload(file, feed ? 'rss_news' : 'local_dataset'))
  }

  const tabs = (
    <nav className="flex gap-3 border-b border-slate-200 text-xs" role="tablist">
      {(
        [
          ['sources', 'Sources'],
          ['semantic', 'Glossary & Metrics'],
        ] as const
      ).map(([key, label]) => (
        <button
          key={key}
          type="button"
          role="tab"
          aria-selected={tab === key}
          className={`-mb-px border-b-2 pb-1 ${tab === key ? 'border-sky-600 font-semibold text-sky-700' : 'border-transparent text-slate-500 hover:text-slate-700'}`}
          onClick={() => setTab(key)}
          data-testid={`sources-tab-${key}`}
        >
          {label}
        </button>
      ))}
    </nav>
  )

  if (tab === 'semantic') {
    return (
      <div className="space-y-3">
        {tabs}
        <SemanticPanel refreshKey={semanticKey} />
      </div>
    )
  }

  return (
    <section className="space-y-4" data-testid="sources-panel">
      {tabs}
      <div>
        <h2 className="text-sm font-semibold text-slate-700">Add data</h2>
        <label className="mt-2 flex cursor-pointer flex-col items-center rounded-lg border-2 border-dashed border-slate-300 p-3 text-center text-xs text-slate-500 hover:border-sky-400">
          <span>📥 Upload CSV, Parquet, JSON, or RSS/Atom XML</span>
          <input
            type="file"
            className="hidden"
            accept=".csv,.parquet,.json,.jsonl,.xml,.rss,.atom"
            disabled={busy}
            data-testid="upload-input"
            onChange={(e) => {
              const file = e.target.files?.[0]
              if (file) upload(file)
              e.target.value = ''
            }}
          />
        </label>
        <form
          className="mt-2 flex gap-1"
          onSubmit={(e) => {
            e.preventDefault()
            if (url) void run(() => api.ingest(urlKind, { url })).then(() => setUrl(''))
          }}
        >
          <select
            className="rounded border border-slate-300 px-1 text-xs"
            value={urlKind}
            onChange={(e) => setUrlKind(e.target.value as 'web_url' | 'rss_news')}
          >
            <option value="web_url">Page</option>
            <option value="rss_news">RSS</option>
          </select>
          <input
            className="min-w-0 flex-1 rounded border border-slate-300 px-2 py-1 text-xs"
            placeholder="https://…"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
          />
          <button className="rounded bg-slate-800 px-2 text-xs text-white disabled:opacity-50" disabled={busy || !url}>
            Add
          </button>
        </form>
        {busy && <p className="mt-1 text-xs text-sky-700">Ingesting…</p>}
        {message && (
          <p className={`mt-1 text-xs ${message.ok ? 'text-emerald-700' : 'text-rose-600'}`} data-testid="ingest-message">
            {message.text}
          </p>
        )}
      </div>

      <div>
        <h2 className="text-sm font-semibold text-slate-700">Datasets ({datasets.length})</h2>
        <ul className="mt-1 space-y-1" data-testid="dataset-list">
          {datasets.map((ds) => (
            <li key={ds.id} className="rounded border border-slate-200 bg-white text-xs">
              <button type="button" className="flex w-full items-center gap-2 px-2 py-1 text-left" onClick={() => setOpen(open === ds.id ? null : ds.id)}>
                <span>🗂️</span>
                <span className="font-medium text-slate-800">{ds.name}</span>
                <span className="ml-auto text-slate-400">{ds.row_count.toLocaleString()} rows</span>
              </button>
              {open === ds.id && (
                <table className="w-full border-t border-slate-100">
                  <tbody>
                    {ds.columns.map((c) => (
                      <tr key={c.name} className="align-top">
                        <td className="px-2 py-0.5 font-mono text-slate-700">{c.name}</td>
                        <td className="px-1 text-slate-400">{c.dtype.toLowerCase()}</td>
                        <td className="px-2 text-slate-500" title={`${c.null_pct}% null`}>
                          {c.min !== null && c.max !== null ? `${c.min} … ${c.max}` : `${c.distinct_count} distinct`}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </li>
          ))}
        </ul>
      </div>

      <div>
        <h2 className="text-sm font-semibold text-slate-700">Documents ({documents.length})</h2>
        <ul className="mt-1 max-h-72 space-y-1 overflow-auto" data-testid="document-list">
          {documents.map((d) => (
            <li key={d.id} className="truncate text-xs text-slate-600" title={d.source_uri}>
              📄 {d.title}
            </li>
          ))}
        </ul>
      </div>
    </section>
  )
}
