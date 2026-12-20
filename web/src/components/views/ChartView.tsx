import { BarChart, LineChart, PieChart, ScatterChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { useEffect, useMemo, useRef, useState } from 'react'

import { useIsCompact } from '../../lib/useMediaQuery'

echarts.use([BarChart, LineChart, PieChart, ScatterChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

const MAX_LEGEND = 6

interface Series {
  name?: string
  data?: unknown[]
}

const fmt = (v: unknown) => (typeof v === 'number' ? v.toLocaleString(undefined, { maximumFractionDigits: 1 }) : String(v ?? '—'))

/**
 * Renders the backend-built ECharts option; the UI adds only layout. Below 640px a fixed readout
 * bar above the chart replaces the floating tooltip (finger-drag scrubbing, echarts#16454), and
 * more than 6 series collapse into a scrollable legend chip strip.
 */
export function ChartView({ option }: { option: Record<string, unknown> }) {
  const ref = useRef<HTMLDivElement>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)
  const compact = useIsCompact()
  const series = useMemo(() => (Array.isArray(option.series) ? (option.series as Series[]) : []), [option])
  const categories = useMemo(() => {
    const axis = option.xAxis as { data?: unknown[] } | undefined
    return Array.isArray(axis?.data) ? axis.data.map(String) : []
  }, [option])
  const scrub = compact && categories.length > 0
  const chips = series.length > MAX_LEGEND
  const [index, setIndex] = useState<number | null>(null)
  const [hidden, setHidden] = useState<Set<string>>(new Set())
  // The palette ECharts actually resolved, so legend chips match the drawn series.
  const [palette, setPalette] = useState<string[]>([])

  useEffect(() => {
    if (!ref.current) return
    const chart = echarts.init(ref.current)
    chartRef.current = chart
    const tooltip = { ...(option.tooltip as object), confine: true, triggerOn: 'mousemove|click' }
    chart.setOption({
      grid: compact ? { left: 52, right: 12, top: 16, bottom: 28 } : { left: 60, right: 50, top: 40, bottom: chips ? 40 : 70 },
      ...option,
      tooltip: scrub ? { ...tooltip, showContent: false, axisPointer: { type: 'line' } } : tooltip,
      ...(chips || compact ? { legend: { show: false } } : {}),
      ...(compact && categories.length ? { xAxis: { ...(option.xAxis as object), name: '' } } : {}),
    })
    const resolved = (chart.getOption() as { color?: unknown }).color
    setPalette(Array.isArray(resolved) ? resolved.map(String) : [])
    if (scrub) {
      chart.on('updateAxisPointer', (event) => {
        const info = (event as { axesInfo?: { value: number }[] }).axesInfo?.[0]
        if (info && Number.isInteger(info.value)) setIndex(info.value)
      })
    }
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(ref.current)
    return () => {
      observer.disconnect()
      chart.dispose()
      chartRef.current = null
      setHidden(new Set())
    }
  }, [option, compact, scrub, chips, categories.length])

  const at = index ?? categories.length - 1
  const toggle = (name: string) => {
    chartRef.current?.dispatchAction({ type: 'legendToggleSelect', name })
    setHidden((prev) => {
      const next = new Set(prev)
      if (!next.delete(name)) next.add(name)
      return next
    })
  }
  const showChips = chips || (compact && series.length > 1 && categories.length > 0)

  return (
    <div className="min-w-0">
      {scrub && (
        <div
          className="mb-1 flex min-h-[2rem] items-center gap-3 overflow-x-auto rounded bg-slate-50 px-2 text-xs whitespace-nowrap text-slate-600"
          data-testid="chart-readout"
          aria-live="polite"
        >
          <span className="font-semibold text-slate-800" data-testid="chart-readout-label">
            {categories[at]}
          </span>
          {series
            .filter((s) => !hidden.has(s.name ?? ''))
            .map((s, i) => (
              <span key={s.name ?? i}>
                {s.name}: <span className="font-mono text-slate-800">{fmt(s.data?.[at])}</span>
              </span>
            ))}
        </div>
      )}
      <div ref={ref} className="w-full" style={{ height: compact ? 180 : 300 }} data-testid="chart" />
      {showChips && (
        <div className="mt-1 flex gap-1.5 overflow-x-auto pb-1" data-testid="legend-chips">
          {series.map((s, i) => {
            const name = s.name ?? `Series ${i + 1}`
            const off = hidden.has(name)
            return (
              <button
                key={name}
                type="button"
                aria-pressed={!off}
                onClick={() => toggle(name)}
                className={`flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] ${off ? 'border-slate-200 text-slate-400 line-through' : 'border-slate-300 text-slate-700'}`}
              >
                <span className="h-2 w-2 rounded-full" style={{ background: off || !palette.length ? '#cbd5e1' : palette[i % palette.length] }} />
                {name}
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}
