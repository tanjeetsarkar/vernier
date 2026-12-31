import { useState, type FormEvent } from 'react'

import { api } from '../api/client'
import type { MergePolicy, ResearchPack, SectionSlot, VizType } from '../api/reportTypes'

const QUICK_VIZ_TYPES: VizType[] = [
  'kpi_sparkline_grid',
  'bar',
  'grouped_bar',
  'stacked_bar',
  'line',
  'waterfall',
  'scatter',
  'heatmap',
  'network_graph',
  'comparison_matrix',
  'timeline_gantt',
]

function slugSlot(raw: string, fallback: string): string {
  return (
    raw
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '')
      .slice(0, 48) || fallback
  )
}

interface Props {
  onCreated: (pack: ResearchPack) => void
  onClose: () => void
}

/** Visual Research Pack Builder configuring domain schema + default Report Blueprint slots. */
export function PackBuilderModal({ onCreated, onClose }: Props) {
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [keywords, setKeywords] = useState('')
  const [facets, setFacets] = useState('Executive Thesis, Key Metrics, Trends, Risks')
  const [entities, setEntities] = useState('Subject, Organization, Competitor, Metric, Risk')
  const [relations, setRelations] = useState('COMPETES_WITH, MADE_BY, HAS_RISK, MEASURED_BY')
  const [slots, setSlots] = useState<SectionSlot[]>([
    {
      slot_id: 'exec_summary',
      title: 'Executive Summary',
      purpose: 'Top-line synthesis and key takeaway.',
      order: 0,
      allowed_block_kinds: ['executive_summary'],
      preferred_viz_types: ['kpi_sparkline_grid'],
      merge_policy: 'merge_in_place',
      locked: false,
      status: 'empty',
    },
    {
      slot_id: 'key_trends',
      title: 'Trends & Visual Evidence',
      purpose: 'Primary quantitative charts and comparisons.',
      order: 1,
      allowed_block_kinds: ['chart', 'narrative_section'],
      preferred_viz_types: ['bar', 'line'],
      merge_policy: 'merge_in_place',
      locked: false,
      status: 'empty',
    },
  ])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const addSlot = () => {
    const idx = slots.length
    setSlots([
      ...slots,
      {
        slot_id: `section_${idx + 1}`,
        title: `Section ${idx + 1}`,
        purpose: 'Describe what findings belong in this section.',
        order: idx,
        allowed_block_kinds: ['narrative_section', 'chart'],
        preferred_viz_types: ['bar'],
        merge_policy: 'merge_in_place',
        locked: false,
        status: 'empty',
      },
    ])
  }

  const updateSlot = (index: number, patch: Partial<SectionSlot>) => {
    setSlots((prev) => prev.map((s, i) => (i === index ? { ...s, ...patch } : s)))
  }

  const toggleViz = (index: number, vt: VizType) => {
    setSlots((prev) =>
      prev.map((s, i) => {
        if (i !== index) return s
        const next = s.preferred_viz_types.includes(vt)
          ? s.preferred_viz_types.filter((v) => v !== vt)
          : [...s.preferred_viz_types, vt]
        return { ...s, preferred_viz_types: next }
      }),
    )
  }

  const removeSlot = (index: number) =>
    setSlots((prev) => prev.filter((_, i) => i !== index).map((s, i) => ({ ...s, order: i })))

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim()) return
    setBusy(true)
    setError(null)
    const splitCsv = (raw: string) =>
      raw
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean)
    try {
      const normalizedSlots = slots.map((s, idx) => ({
        ...s,
        slot_id: slugSlot(s.title, `slot_${idx + 1}`),
        order: idx,
      }))
      const created = await api.createCustomPack({
        name: name.trim(),
        description: description.trim(),
        trigger_keywords: splitCsv(keywords),
        default_facets: splitCsv(facets).slice(0, 6),
        entity_types: splitCsv(entities),
        relation_types: splitCsv(relations),
        blueprint_slots: normalizedSlots,
      })
      onCreated(created)
      onClose()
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
      aria-label="Research Pack Builder"
      data-testid="pack-builder-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4"
    >
      <div className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-[var(--radius-card)] border border-border bg-surface shadow-2xl">
        <header className="flex items-center justify-between border-b border-border px-4 py-3">
          <div>
            <h2 className="text-sm font-semibold text-ink">Research Pack Builder</h2>
            <p className="text-[11px] text-ink-muted">
              Define <em>what domain</em> you are studying: default Living Brief sections, entity types, and relations.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Research Pack Builder"
            className="rounded-full p-1.5 text-ink-muted hover:bg-surface-subtle hover:text-ink"
          >
            ✕
          </button>
        </header>

        <form onSubmit={(e) => void handleSubmit(e)} className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 text-xs">
          {error && (
            <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
              {error}
            </p>
          )}

          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block space-y-1">
              <span className="font-medium text-ink">Pack name</span>
              <input
                required
                data-testid="pack-name-input"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g. Climate & Grid Storage"
                className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-ink">Trigger keywords (comma-separated)</span>
              <input
                value={keywords}
                onChange={(e) => setKeywords(e.target.value)}
                placeholder="solar, battery, grid, tariff"
                className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
              />
            </label>
          </div>

          <label className="block space-y-1">
            <span className="font-medium text-ink">Description</span>
            <input
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Tracks capacity, curtailment, and policy economics."
              className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
            />
          </label>

          <div className="grid gap-3 sm:grid-cols-3">
            <label className="block space-y-1">
              <span className="font-medium text-ink">Research angles (up to 6)</span>
              <input
                required
                value={facets}
                onChange={(e) => setFacets(e.target.value)}
                className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-ink">Entity types</span>
              <input
                required
                value={entities}
                onChange={(e) => setEntities(e.target.value)}
                className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-ink">Relation types</span>
              <input
                value={relations}
                onChange={(e) => setRelations(e.target.value)}
                className="w-full rounded-[var(--radius-control)] border border-border bg-canvas px-2.5 py-1.5 text-ink"
              />
            </label>
          </div>

          <section className="space-y-2.5">
            <div className="flex items-center justify-between">
              <h3 className="font-semibold text-ink">Default Living Brief Blueprint ({slots.length})</h3>
              <button
                type="button"
                data-testid="pack-add-slot-btn"
                onClick={addSlot}
                className="rounded-[var(--radius-control)] border border-border px-2.5 py-1 font-medium text-brand hover:border-brand"
              >
                + Add Section Slot
              </button>
            </div>
            <div className="space-y-2">
              {slots.map((slot, idx) => (
                <div
                  key={`${slot.slot_id}-${idx}`}
                  className="space-y-2 rounded-[var(--radius-card)] border border-border bg-surface-subtle/40 p-3"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      value={slot.title}
                      onChange={(e) => updateSlot(idx, { title: e.target.value })}
                      aria-label={`Slot ${idx + 1} title`}
                      className="min-w-40 flex-1 rounded border border-border bg-canvas px-2 py-1 font-medium text-ink"
                    />
                    <select
                      aria-label={`Slot ${idx + 1} merge policy`}
                      value={slot.merge_policy}
                      onChange={(e) => updateSlot(idx, { merge_policy: e.target.value as MergePolicy })}
                      className="rounded border border-border bg-canvas px-2 py-1 text-ink"
                    >
                      <option value="merge_in_place">Merge in place</option>
                      <option value="append_subpoint">Append subpoint</option>
                      <option value="replace">Replace (KPIs)</option>
                    </select>
                    {slots.length > 1 && (
                      <button
                        type="button"
                        onClick={() => removeSlot(idx)}
                        className="text-danger hover:underline"
                      >
                        Remove
                      </button>
                    )}
                  </div>
                  <input
                    value={slot.purpose}
                    onChange={(e) => updateSlot(idx, { purpose: e.target.value })}
                    aria-label={`Slot ${idx + 1} purpose`}
                    className="w-full rounded border border-border bg-canvas px-2 py-1 text-[11px] text-ink-muted"
                  />
                  <div className="flex flex-wrap gap-1">
                    {QUICK_VIZ_TYPES.map((vt) => {
                      const active = slot.preferred_viz_types.includes(vt)
                      return (
                        <button
                          key={vt}
                          type="button"
                          onClick={() => toggleViz(idx, vt)}
                          className={`rounded-full px-2 py-0.5 font-mono text-[10px] ${
                            active
                              ? 'bg-brand text-white'
                              : 'border border-border bg-surface text-ink-muted hover:border-brand'
                          }`}
                        >
                          {vt}
                        </button>
                      )
                    })}
                  </div>
                </div>
              ))}
            </div>
          </section>

          <footer className="flex justify-end gap-2 border-t border-border pt-3">
            <button
              type="button"
              onClick={onClose}
              className="rounded-[var(--radius-control)] border border-border px-3 py-1.5 font-medium text-ink"
            >
              Cancel
            </button>
            <button
              type="submit"
              data-testid="pack-save-btn"
              disabled={busy || !name.trim()}
              className="rounded-[var(--radius-control)] bg-brand px-4 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
            >
              {busy ? 'Saving…' : 'Save Research Pack'}
            </button>
          </footer>
        </form>
      </div>
    </div>
  )
}
