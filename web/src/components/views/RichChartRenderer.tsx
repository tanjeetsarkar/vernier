import {
  BarChart,
  BoxplotChart,
  EffectScatterChart,
  FunnelChart,
  GraphChart,
  HeatmapChart,
  LineChart,
  MapChart,
  SankeyChart,
  ScatterChart,
  SunburstChart,
  TreemapChart,
} from 'echarts/charts'
import {
  GeoComponent,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  VisualMapComponent,
} from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { useEffect, useRef, useState } from 'react'

import type { RichVizSpec } from '../../api/reportTypes'
import type { ComparisonMatrixSpec, KpiItem } from '../../api/types'
import { buildRichVizOption } from '../../lib/richVizOptions'
import { useSheet } from '../../lib/sheet'
import { useIsCompact } from '../../lib/useMediaQuery'
import { useIsDark } from '../../lib/useTheme'
import { ComparisonMatrixView } from './ComparisonMatrixView'
import { KpiStripView } from './KpiStripView'
import { TableView } from './TableView'

echarts.use([
  BarChart,
  LineChart,
  ScatterChart,
  EffectScatterChart,
  HeatmapChart,
  BoxplotChart,
  TreemapChart,
  SunburstChart,
  SankeyChart,
  FunnelChart,
  GraphChart,
  MapChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  VisualMapComponent,
  GeoComponent,
  CanvasRenderer,
])

let worldMapRegistered = false

async function ensureGeoMap(spec: RichVizSpec): Promise<string> {
  if (spec.options?.geojson && typeof spec.options.geojson === 'object') {
    const customName = `custom_${spec.viz_id}`
    echarts.registerMap(customName, spec.options.geojson as Parameters<typeof echarts.registerMap>[1])
    return customName
  }
  if (!worldMapRegistered) {
    const geo = await import('../../lib/geo/worldMini.json')
    echarts.registerMap('vernier_world', geo.default as unknown as Parameters<typeof echarts.registerMap>[1])
    worldMapRegistered = true
  }
  return 'vernier_world'
}

function BackingDataDetails({ spec }: { spec: RichVizSpec }) {
  const columns = spec.data.length > 0 ? Array.from(new Set(spec.data.flatMap((r) => Object.keys(r)))) : []
  const rows = spec.data.map((r) => columns.map((c) => r[c] ?? null))
  return (
    <div className="space-y-4 text-xs" data-testid="rich-viz-inspect-details">
      <div className="flex flex-wrap gap-2 text-ink-muted">
        <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-mono">{spec.viz_type}</span>
        {spec.snapshot_id && (
          <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-mono">
            snapshot: {spec.snapshot_id}
          </span>
        )}
        {spec.source_ids.length > 0 && (
          <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-mono">
            sources: {spec.source_ids.join(', ')}
          </span>
        )}
      </div>
      {spec.backing_sql && (
        <div>
          <p className="mb-1 font-semibold text-ink">Backing SQL</p>
          <pre className="overflow-x-auto rounded-[var(--radius-control)] border border-border bg-surface-subtle p-2.5 font-mono text-[11px] text-ink">
            {spec.backing_sql}
          </pre>
        </div>
      )}
      {columns.length > 0 ? (
        <TableView columns={columns} rows={rows} />
      ) : (
        <p className="text-ink-subtle">No inline rows attached to this visualization.</p>
      )}
    </div>
  )
}

/**
 * Unified visualization renderer covering all 27 `VizType` specs using ECharts 6 (zero CDN calls)
 * plus native React `KpiStripView` and `ComparisonMatrixView`.
 */
export function RichChartRenderer({ spec }: { spec: RichVizSpec }) {
  const ref = useRef<HTMLDivElement>(null)
  const dark = useIsDark()
  const compact = useIsCompact()
  const sheet = useSheet()
  const [mapReadyName, setMapReadyName] = useState<string>(
    spec.viz_type === 'geo_choropleth' || spec.viz_type === 'geo_point_map' ? '' : 'vernier_world',
  )
  const isGeo = spec.viz_type === 'geo_choropleth' || spec.viz_type === 'geo_point_map'

  useEffect(() => {
    if (!isGeo) return
    let live = true
    void ensureGeoMap(spec).then((name) => {
      if (live) setMapReadyName(name)
    })
    return () => {
      live = false
    }
  }, [isGeo, spec])

  useEffect(() => {
    if (
      spec.viz_type === 'kpi_sparkline_grid' ||
      spec.viz_type === 'comparison_matrix' ||
      !ref.current ||
      (isGeo && !mapReadyName)
    ) {
      return
    }
    const chart = echarts.init(ref.current)
    chart.setOption(buildRichVizOption(spec, { dark, compact, mapName: mapReadyName || 'vernier_world' }))
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(ref.current)
    return () => {
      observer.disconnect()
      chart.dispose()
    }
  }, [spec, dark, compact, isGeo, mapReadyName])

  const openInspect = () => {
    sheet.open(`Inspect Data · ${spec.title}`, <BackingDataDetails spec={spec} />)
  }

  return (
    <div
      className="min-w-0 rounded-[var(--radius-control)] border border-border/70 bg-canvas/40 p-3"
      data-testid="rich-viz-card"
      data-viz-type={spec.viz_type}
    >
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate text-xs font-semibold text-ink">{spec.title}</p>
          {spec.subtitle && <p className="truncate text-[11px] text-ink-muted">{spec.subtitle}</p>}
        </div>
        <div className="flex items-center gap-2 text-[11px]">
          <span className="rounded-full bg-surface-subtle px-2 py-0.5 font-mono text-ink-subtle">
            {spec.viz_type.replaceAll('_', ' ')}
          </span>
          {(spec.backing_sql || spec.snapshot_id || spec.data.length > 0) && (
            <button
              type="button"
              data-testid="rich-viz-inspect-button"
              onClick={openInspect}
              className="font-medium text-brand hover:underline"
            >
              Inspect Data
            </button>
          )}
        </div>
      </div>

      {spec.viz_type === 'kpi_sparkline_grid' ? (
        <KpiStripView
          items={spec.data.map((d): KpiItem => ({
            label: String(d.label ?? ''),
            value: String(d.value ?? '—'),
            raw_value: typeof d.raw_value === 'number' ? d.raw_value : null,
            delta_label: d.delta_label ? String(d.delta_label) : null,
            status: (d.status as KpiItem['status']) ?? 'neutral',
            sparkline: Array.isArray(d.sparkline) ? (d.sparkline as number[]) : [],
            meaning: d.meaning ? String(d.meaning) : null,
          }))}
        />
      ) : spec.viz_type === 'comparison_matrix' ? (
        <ComparisonMatrixView
          spec={
            ((spec.options?.matrix as ComparisonMatrixSpec | undefined) ?? {
              entities: Array.isArray(spec.options?.entities)
                ? (spec.options?.entities as string[])
                : Object.keys(spec.data[0] ?? {}).slice(1),
              groups: [
                {
                  group: spec.title,
                  rows: spec.data.map((r) => {
                    const keys = Object.keys(r)
                    return {
                      label: String(r[keys[0]] ?? ''),
                      values: keys.slice(1).map((k) => (r[k] as string | number | boolean | null) ?? null),
                    }
                  }),
                },
              ],
            }) as ComparisonMatrixSpec
          }
        />
      ) : (
        <div
          ref={ref}
          className="w-full"
          style={{ height: compact ? 200 : 280 }}
          data-testid="rich-viz-canvas"
        />
      )}
    </div>
  )
}
