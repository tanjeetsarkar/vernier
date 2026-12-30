import { useEffect, useState } from 'react'

import { api } from '../api/client'
import { ALL_VIZ_TYPES, type MergePolicy, type ReportBlueprint, type SectionSlot, type VizType } from '../api/reportTypes'

interface Props {
  projectId: string
  onSaved: (bp: ReportBlueprint) => void
  onClose?: () => void
}

function slugify(raw: string): string {
  const cleaned = raw.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 48)
  return cleaned && /^[a-z0-9]/.test(cleaned) ? cleaned : 'custom_section'
}

/**
 * Report Blueprint / Outline editor:
 * - Drag-and-drop (HTML5 DnD) + accessible Up/Down buttons for slot reordering
 * - Rename titles, edit purposes, toggle `locked`, pick `merge_policy`, pin `preferred_viz_types`
 * - Add/remove slots enforcing `max_slots`
 */
export function ReportBlueprintDrawer({ projectId, onSaved, onClose }: Props) {
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const [bp, setBp] = useState<ReportBlueprint | null>(null)
  const [slots, setSlots] = useState<SectionSlot[]>([])
  const [dragIdx, setDragIdx] = useState<number | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const loading = loadedKey !== projectId

  useEffect(() => {
    let live = true
    api.reportBlueprint(projectId).then(
      (res) => {
        if (!live) return
        setBp(res)
        setSlots([...res.slots].sort((a, b) => a.order - b.order))
        setError(null)
        setLoadedKey(projectId)
      },
      (e: unknown) => {
        if (!live) return
        setError(e instanceof Error ? e.message : String(e))
        setLoadedKey(projectId)
      },
    )
    return () => {
      live = false
    }
  }, [projectId])

  const move = (from: number, to: number) => {
    if (to < 0 || to >= slots.length || from === to) return
    const copy = [...slots]
    const [item] = copy.splice(from, 1)
    copy.splice(to, 0, item)
    setSlots(copy.map((s, idx) => ({ ...s, order: idx })))
  }

  const updateSlot = (idx: number, patch: Partial<SectionSlot>) => {
    setSlots((prev) => prev.map((s, i) => (i === idx ? { ...s, ...patch } : s)))
  }

  const toggleViz = (idx: number, vt: VizType) => {
    setSlots((prev) =>
      prev.map((s, i) => {
        if (i !== idx) return s
        const has = s.preferred_viz_types.includes(vt)
        return {
          ...s,
          preferred_viz_types: has
            ? s.preferred_viz_types.filter((x) => x !== vt)
            : [...s.preferred_viz_types, vt],
        }
      }),
    )
  }

  const addSlot = () => {
    if (!bp || slots.length >= bp.max_slots) return
    let candidate = `section_${slots.length + 1}`
    const existing = new Set(slots.map((s) => s.slot_id))
    let n = slots.length + 1
    while (existing.has(candidate)) {
      n += 1
      candidate = slugify(`section_${n}`)
    }
    setSlots((prev) => [
      ...prev,
      {
        slot_id: candidate,
        title: `New Section ${n}`,
        purpose: 'Describe what findings belong in this canonical section.',
        order: prev.length,
        allowed_block_kinds: ['narrative_section', 'chart'],
        preferred_viz_types: [],
        merge_policy: 'merge_in_place',
        locked: false,
        status: 'empty',
      },
    ])
  }

  const removeSlot = (idx: number) => {
    if (slots.length <= 1) return
    setSlots((prev) => prev.filter((_, i) => i !== idx).map((s, i) => ({ ...s, order: i })))
  }

  const handleSave = async () => {
    if (!bp) return
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const updated = await api.updateReportBlueprint(projectId, {
        title: bp.title,
        max_slots: bp.max_slots,
        slots: slots.map((s, idx) => ({ ...s, order: idx })),
      })
      setBp(updated)
      setSlots([...updated.slots].sort((a, b) => a.order - b.order))
      setNotice(`Saved Blueprint v${updated.version}.`)
      onSaved(updated)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <p className="text-xs text-ink-muted">Loading report outline…</p>
  if (!bp) {
    return (
      <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-xs text-danger">
        {error ?? 'Report blueprint unavailable.'}
      </p>
    )
  }

  const atCap = slots.length >= bp.max_slots

  return (
    <div className="space-y-4 text-xs" data-testid="blueprint-drawer">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-ink-muted">
            Canonical Table of Contents · <span className="font-mono">v{bp.version}</span> ·{' '}
            <span className="font-mono">
              {slots.length}/{bp.max_slots} slots
            </span>
          </p>
          <p className="mt-0.5 text-[11px] text-ink-subtle">
            Follow-up runs merge into matching slots. Locked sections never get overwritten—AI stages a suggestion card instead.
          </p>
        </div>
        <button
          type="button"
          data-testid="blueprint-add-slot"
          disabled={atCap}
          onClick={addSlot}
          title={atCap ? `Maximum ${bp.max_slots} slots reached` : 'Add canonical section'}
          className="rounded-[var(--radius-control)] border border-border bg-surface-subtle px-2.5 py-1 font-medium text-ink hover:border-brand disabled:opacity-40"
        >
          + Add slot
        </button>
      </div>

      <div className="space-y-2.5" data-testid="blueprint-slot-list">
        {slots.map((slot, idx) => (
          <div
            key={slot.slot_id}
            draggable
            onDragStart={() => setDragIdx(idx)}
            onDragOver={(e) => e.preventDefault()}
            onDrop={() => {
              if (dragIdx !== null) move(dragIdx, idx)
              setDragIdx(null)
            }}
            data-testid={`blueprint-slot-${slot.slot_id}`}
            className={`space-y-2 rounded-[var(--radius-card)] border p-3 ${
              slot.locked ? 'border-accent/60 bg-accent-soft/20' : 'border-border bg-surface'
            }`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="cursor-grab font-mono text-[10px] text-ink-subtle select-none" title="Drag to reorder">
                ⋮⋮
              </span>
              <input
                type="text"
                aria-label={`Title for ${slot.slot_id}`}
                value={slot.title}
                onChange={(e) => updateSlot(idx, { title: e.target.value })}
                className="min-w-[140px] flex-1 rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1 font-medium text-ink"
              />
              <span className="rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-[10px] text-ink-subtle">
                {slot.slot_id}
              </span>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  aria-label={`Move ${slot.title} up`}
                  disabled={idx === 0}
                  onClick={() => move(idx, idx - 1)}
                  className="rounded border border-border px-1.5 py-0.5 text-[11px] hover:border-brand disabled:opacity-30"
                >
                  ↑
                </button>
                <button
                  type="button"
                  aria-label={`Move ${slot.title} down`}
                  disabled={idx === slots.length - 1}
                  onClick={() => move(idx, idx + 1)}
                  className="rounded border border-border px-1.5 py-0.5 text-[11px] hover:border-brand disabled:opacity-30"
                >
                  ↓
                </button>
                <button
                  type="button"
                  data-testid={`blueprint-lock-${slot.slot_id}`}
                  aria-pressed={slot.locked}
                  onClick={() => updateSlot(idx, { locked: !slot.locked })}
                  className={`rounded border px-2 py-0.5 text-[11px] font-medium ${
                    slot.locked
                      ? 'border-accent bg-accent-soft text-accent'
                      : 'border-border text-ink-muted hover:border-accent'
                  }`}
                >
                  {slot.locked ? 'Locked' : 'Lock'}
                </button>
                <button
                  type="button"
                  aria-label={`Remove ${slot.title}`}
                  disabled={slots.length <= 1}
                  onClick={() => removeSlot(idx)}
                  className="rounded border border-border px-1.5 py-0.5 text-[11px] text-danger hover:bg-danger-soft disabled:opacity-30"
                >
                  ×
                </button>
              </div>
            </div>

            <textarea
              rows={2}
              aria-label={`Purpose for ${slot.slot_id}`}
              value={slot.purpose}
              onChange={(e) => updateSlot(idx, { purpose: e.target.value })}
              className="w-full resize-none rounded-[var(--radius-control)] border border-border bg-canvas px-2 py-1 text-[11px] text-ink-muted"
            />

            <div className="flex flex-wrap items-center gap-2">
              <label className="inline-flex items-center gap-1.5 text-[11px] text-ink-muted">
                Merge:
                <select
                  value={slot.merge_policy}
                  onChange={(e) => updateSlot(idx, { merge_policy: e.target.value as MergePolicy })}
                  className="rounded border border-border bg-canvas px-1.5 py-0.5 text-[11px] text-ink"
                >
                  <option value="merge_in_place">Merge in place</option>
                  <option value="append_subpoint">Append subpoint</option>
                  <option value="replace">Replace</option>
                </select>
              </label>
              <span className="rounded-full bg-surface-subtle px-2 py-0.5 text-[10px] text-ink-subtle capitalize">
                {slot.status}
              </span>
            </div>

            <details className="text-[11px]">
              <summary className="cursor-pointer text-ink-muted hover:text-ink">
                Preferred charts ({slot.preferred_viz_types.length})
              </summary>
              <div className="mt-1.5 flex flex-wrap gap-1">
                {ALL_VIZ_TYPES.map((vt) => {
                  const active = slot.preferred_viz_types.includes(vt)
                  return (
                    <button
                      key={vt}
                      type="button"
                      onClick={() => toggleViz(idx, vt)}
                      className={`rounded-full border px-2 py-0.5 font-mono text-[10px] ${
                        active
                          ? 'border-brand bg-brand-soft text-brand'
                          : 'border-border text-ink-subtle hover:border-border-strong'
                      }`}
                    >
                      {vt}
                    </button>
                  )
                })}
              </div>
            </details>
          </div>
        ))}
      </div>

      <div className="space-y-2 border-t border-border pt-3">
        {error && (
          <p role="alert" className="rounded-[var(--radius-control)] bg-danger-soft px-3 py-2 text-danger">
            {error}
          </p>
        )}
        {notice && (
          <p className="rounded-[var(--radius-control)] bg-ok-soft px-3 py-2 text-ok" data-testid="blueprint-notice">
            {notice}
          </p>
        )}
        <div className="flex items-center justify-end gap-2">
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              className="rounded-[var(--radius-control)] border border-border px-3 py-1.5 text-ink-muted hover:text-ink"
            >
              Close
            </button>
          )}
          <button
            type="button"
            data-testid="blueprint-save"
            disabled={saving}
            onClick={() => void handleSave()}
            className="rounded-[var(--radius-control)] bg-brand px-4 py-1.5 font-medium text-white hover:bg-brand-hover disabled:opacity-50"
          >
            {saving ? 'Saving…' : 'Save Outline'}
          </button>
        </div>
      </div>
    </div>
  )
}
