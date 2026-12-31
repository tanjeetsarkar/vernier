import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { ModelCatalogItem } from '../api/settingsTypes'

const TIER_LABELS: Record<string, string> = {
  fast: 'Fast',
  deep_research: 'Deep Research',
  reasoning: 'Reasoning',
}

interface Props {
  value: string
  onChange: (modelId: string) => void
  disabled?: boolean
  refreshKey?: string | number
}

/** Inline model switcher pill grouped by role/tier (governed by Admin allowlist). */
export function ModelSelectorPill({ value, onChange, disabled = false, refreshKey }: Props) {
  const [models, setModels] = useState<ModelCatalogItem[]>([])
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    let live = true
    Promise.all([
      api.availableModels(),
      api.mySettings().catch(() => null),
    ]).then(
      ([avail, me]) => {
        if (!live) return
        setModels(avail)
        setLoaded(true)
        if (!value && me) {
          const pref = me.default_model_id ?? me.preferences.default_model_id
          if (pref && avail.some((m) => m.model_id === pref)) {
            onChange(pref)
          }
        }
      },
      () => {
        if (live) setLoaded(true)
      },
    )
    return () => {
      live = false
    }
    // Intentionally omit `value`/`onChange` so manual changes aren't overwritten on re-render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshKey])

  if (!loaded || models.length === 0) return null

  const grouped = new Map<string, ModelCatalogItem[]>()
  for (const m of models) {
    const list = grouped.get(m.tier) ?? []
    list.push(m)
    grouped.set(m.tier, list)
  }

  return (
    <label className="inline-flex min-w-0 items-center gap-1 rounded-full border border-border bg-surface-subtle px-2 py-1 text-[11px] text-ink-muted">
      <span className="sr-only">Model</span>
      <select
        data-testid="model-selector-pill"
        aria-label="Select model"
        disabled={disabled}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="max-w-[190px] truncate bg-transparent font-medium text-ink focus:outline-none disabled:opacity-50"
      >
        <option value="">Workspace default</option>
        {Array.from(grouped.entries()).map(([tier, items]) => (
          <optgroup key={tier} label={TIER_LABELS[tier] ?? tier}>
            {items.map((m) => (
              <option key={m.model_id} value={m.model_id}>
                {m.display_name}
                {m.supports_vision ? ' · vision' : ''}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
    </label>
  )
}
