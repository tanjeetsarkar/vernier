import { BarChart } from 'echarts/charts'
import { GridComponent } from 'echarts/components'
import { init, use as register } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { useEffect, useRef } from 'react'

import type { BoardDateRange } from './boardGraph'

register([BarChart, GridComponent, CanvasRenderer])

function DateBars({ bins, start, end }: { bins: [string, number][]; start: number; end: number }) {
  const host = useRef<HTMLDivElement>(null)
  const chart = useRef<ReturnType<typeof init>>(null)
  useEffect(() => {
    if (!host.current) return
    const instance = init(host.current)
    chart.current = instance
    const resize = new ResizeObserver(() => instance.resize())
    resize.observe(host.current)
    return () => {
      resize.disconnect()
      instance.dispose()
      chart.current = null
    }
  }, [])
  useEffect(() => {
    chart.current?.setOption({
      animation: false,
      grid: { left: 0, right: 0, top: 2, bottom: 2 },
      xAxis: { type: 'category', data: bins.map(([date]) => date), show: false },
      yAxis: { type: 'value', show: false },
      series: [{
        type: 'bar', silent: true,
        data: bins.map(([, value], index) => ({ value, itemStyle: { color: start <= index && index <= end ? '#1d4ed8' : '#cbd5e1' } })),
      }],
    })
  }, [bins, start, end])
  return <div aria-hidden="true" ref={host} className="h-8 w-full" />
}

export function BoardTimeBar({ bins, range, onChange }: { bins: [string, number][]; range: BoardDateRange | null; onChange: (range: BoardDateRange | null) => void }) {
  const last = bins.length - 1
  if (last < 0) return <p className="text-xs text-slate-600" data-testid="board-time-bar">No dated evidence yet.</p>
  const startAt = range ? bins.findIndex(([date]) => date >= range.start) : 0
  const start = startAt < 0 ? last : startAt
  const end = range ? Math.max(start, bins.findLastIndex(([date]) => date <= range.end)) : last
  function change(from: number, to: number) {
    onChange({ start: bins[from][0], end: bins[to][0] })
  }
  return (
    <section aria-label="Evidence time filter" className="min-w-0 rounded border border-slate-200 p-2" data-testid="board-time-bar">
      <div className="flex items-center justify-between gap-2 text-xs">
        <p aria-live="polite" className="font-medium">Evidence dates: {bins[start][0]} to {bins[end][0]}</p>
        <button type="button" disabled={!range} onClick={() => onChange(null)} className="shrink-0 rounded px-1 text-blue-700 underline disabled:no-underline disabled:opacity-50" data-testid="board-time-reset">Show all</button>
      </div>
      <DateBars bins={bins} start={start} end={end} />
      <div className="grid grid-cols-2 gap-2 text-xs">
        <label>From <input type="range" data-testid="board-time-from" className="block w-full" min={0} max={last} value={start} aria-valuetext={bins[start][0]} disabled={!last} onChange={(event) => change(Math.min(Number(event.target.value), end), end)} /></label>
        <label>To <input type="range" data-testid="board-time-to" className="block w-full" min={0} max={last} value={end} aria-valuetext={bins[end][0]} disabled={!last} onChange={(event) => change(start, Math.max(Number(event.target.value), start))} /></label>
      </div>
    </section>
  )
}
