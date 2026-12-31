import type { RichVizSpec } from '../api/reportTypes'
import { VERNIER_CHART_COLORS, VERNIER_CHART_COLORS_DARK } from './chartTheme'

function num(v: unknown, fallback = 0): number {
  if (typeof v === 'number' && Number.isFinite(v)) return v
  const parsed = Number(v)
  return Number.isFinite(parsed) ? parsed : fallback
}

function keysOf(rows: Record<string, unknown>[]): string[] {
  const seen = new Set<string>()
  for (const row of rows) {
    for (const k of Object.keys(row)) seen.add(k)
  }
  return Array.from(seen)
}

function resolveYFields(enc: Record<string, unknown>, rows: Record<string, unknown>[], xKey: string): string[] {
  const raw = enc.y ?? enc.series
  if (Array.isArray(raw) && raw.length > 0) return raw.map(String)
  if (typeof raw === 'string' && raw.trim()) return [raw]
  const allKeys = keysOf(rows).filter((k) => k !== xKey)
  const numeric = allKeys.filter((k) => rows.some((r) => typeof r[k] === 'number'))
  return numeric.length > 0 ? numeric.slice(0, 6) : allKeys.slice(0, 1)
}

function baseTheme(dark: boolean) {
  const axisLabelColor = dark ? '#A1A1AA' : '#52525B'
  const axisLineColor = dark ? '#2A3540' : '#E5E2DC'
  const splitLineColor = dark ? '#1E2730' : '#F3F1EC'
  return {
    palette: dark ? VERNIER_CHART_COLORS_DARK : VERNIER_CHART_COLORS,
    axisLabelColor,
    axisLineColor,
    splitLineColor,
    tooltip: {
      backgroundColor: '#18181B',
      borderColor: '#2A3540',
      textStyle: { color: '#FAF9F6', fontSize: 12 },
      confine: true,
    },
  }
}

/**
 * Pure ECharts 6 option builder covering all 25 ECharts-backed `VizType` specs
 * (`kpi_sparkline_grid` and `comparison_matrix` are rendered as native React views).
 */
export function buildRichVizOption(
  spec: RichVizSpec,
  { dark = false, compact = false, mapName = 'vernier_world' }: { dark?: boolean; compact?: boolean; mapName?: string } = {},
): Record<string, unknown> {
  const t = baseTheme(dark)
  const rows = spec.data ?? []
  const enc = spec.encoding ?? {}
  const opts = spec.options ?? {}
  const allKeys = keysOf(rows)
  const xKey = String(enc.x ?? allKeys[0] ?? 'category')
  const yKeys = resolveYFields(enc, rows, xKey)
  const yKey = yKeys[0] ?? 'value'
  const categories = rows.map((r) => String(r[xKey] ?? ''))

  const common = {
    color: t.palette,
    backgroundColor: 'transparent',
    textStyle: { fontFamily: 'Plus Jakarta Sans, Inter, sans-serif', color: t.axisLabelColor },
    grid: compact
      ? { left: 48, right: 12, top: 20, bottom: 28, containLabel: true }
      : { left: 48, right: 20, top: 36, bottom: 38, containLabel: true },
    tooltip: { ...t.tooltip, trigger: 'axis' },
    legend: yKeys.length > 1 && !compact ? { textStyle: { color: t.axisLabelColor } } : { show: false },
  }

  const catAxis = {
    type: 'category',
    data: categories,
    axisLabel: { color: t.axisLabelColor },
    axisLine: { lineStyle: { color: t.axisLineColor } },
  }
  const valAxis = {
    type: opts.log_scale ? 'log' : 'value',
    axisLabel: { color: t.axisLabelColor },
    splitLine: { lineStyle: { color: t.splitLineColor } },
  }

  switch (spec.viz_type) {
    case 'line':
    case 'multi_line':
    case 'area':
    case 'stacked_area':
    case 'step_line': {
      const isArea = spec.viz_type === 'area' || spec.viz_type === 'stacked_area'
      const stacked = spec.viz_type === 'stacked_area' || Boolean(opts.stacked)
      const isStep = spec.viz_type === 'step_line'
      return {
        ...common,
        xAxis: catAxis,
        yAxis: valAxis,
        series: yKeys.map((k) => ({
          name: k,
          type: 'line',
          smooth: !isStep,
          ...(isStep ? { step: 'middle' } : {}),
          ...(stacked ? { stack: 'total' } : {}),
          ...(isArea ? { areaStyle: { opacity: 0.22 } } : {}),
          data: rows.map((r) => (r[k] == null ? null : num(r[k]))),
        })),
      }
    }

    case 'bar':
    case 'grouped_bar':
    case 'stacked_bar': {
      const stacked = spec.viz_type === 'stacked_bar' || Boolean(opts.stacked)
      return {
        ...common,
        xAxis: catAxis,
        yAxis: valAxis,
        series: yKeys.map((k) => ({
          name: k,
          type: 'bar',
          ...(stacked ? { stack: 'total' } : {}),
          data: rows.map((r) => (r[k] == null ? null : num(r[k]))),
        })),
      }
    }

    case 'horizontal_bar':
      return {
        ...common,
        xAxis: valAxis,
        yAxis: catAxis,
        series: yKeys.map((k) => ({
          name: k,
          type: 'bar',
          ...(opts.stacked ? { stack: 'total' } : {}),
          data: rows.map((r) => (r[k] == null ? null : num(r[k]))),
        })),
      }

    case 'lollipop': {
      const vals = rows.map((r) => num(r[yKey]))
      return {
        ...common,
        xAxis: catAxis,
        yAxis: valAxis,
        series: [
          {
            name: yKey,
            type: 'bar',
            barWidth: 2,
            data: vals,
            itemStyle: { color: t.palette[0] },
          },
          {
            name: `${yKey} dot`,
            type: 'scatter',
            symbolSize: 10,
            data: vals,
            itemStyle: { color: t.palette[1] },
          },
        ],
      }
    }

    case 'bullet': {
      const targetKey = String(enc.target ?? yKeys[1] ?? 'target')
      const actualVals = rows.map((r) => num(r[yKey]))
      const targetVals = rows.map((r) => num(r[targetKey], num(r[yKey]) * 1.1))
      const maxVal = Math.max(1, ...actualVals, ...targetVals) * 1.15
      return {
        ...common,
        xAxis: { ...valAxis, max: maxVal },
        yAxis: catAxis,
        series: [
          {
            name: 'Range',
            type: 'bar',
            barWidth: 24,
            silent: true,
            itemStyle: { color: dark ? '#26323D' : '#E9E6E0' },
            data: rows.map(() => maxVal),
            z: 1,
          },
          {
            name: yKey,
            type: 'bar',
            barWidth: 10,
            barGap: '-70%',
            itemStyle: { color: t.palette[0] },
            data: actualVals,
            z: 2,
          },
          {
            name: targetKey,
            type: 'scatter',
            symbol: 'rect',
            symbolSize: [4, 22],
            itemStyle: { color: t.palette[1] },
            data: targetVals.map((v, idx) => [v, idx]),
            z: 3,
          },
        ],
      }
    }

    case 'waterfall': {
      const vals = rows.map((r) => num(r[yKey]))
      let running = 0
      const helper: number[] = []
      const pos: (number | '-')[] = []
      const neg: (number | '-')[] = []
      const totals: (number | '-')[] = []
      const totalRe = /\b(total|actual|ending|final|net)\b/i
      for (let i = 0; i < vals.length; i++) {
        const v = vals[i]
        const row = rows[i] ?? {}
        const label = String(row[xKey] ?? '')
        const explicitTotal = row.is_total === true || row.type === 'total'
        const inferredEndTotal =
          i === vals.length - 1 &&
          vals.length >= 3 &&
          totalRe.test(label) &&
          Math.abs(v - running) <= Math.max(1, Math.abs(running) * 0.02)
        if (explicitTotal || inferredEndTotal) {
          helper.push(v < 0 ? v : 0)
          pos.push('-')
          neg.push('-')
          totals.push(Math.abs(v))
          running = v
        } else if (v >= 0) {
          helper.push(running)
          pos.push(v)
          neg.push('-')
          totals.push('-')
          running += v
        } else {
          running += v
          helper.push(running)
          pos.push('-')
          neg.push(Math.abs(v))
          totals.push('-')
        }
      }
      const hasTotals = totals.some((v) => v !== '-')
      return {
        ...common,
        xAxis: catAxis,
        yAxis: valAxis,
        legend: {
          textStyle: { color: t.axisLabelColor },
          data: hasTotals ? ['Increase', 'Decrease', 'Total'] : ['Increase', 'Decrease'],
        },
        series: [
          { name: 'Offset', type: 'bar', stack: 'wf', itemStyle: { color: 'transparent' }, emphasis: { itemStyle: { color: 'transparent' } }, data: helper },
          { name: 'Increase', type: 'bar', stack: 'wf', itemStyle: { color: t.palette[4] }, data: pos },
          { name: 'Decrease', type: 'bar', stack: 'wf', itemStyle: { color: t.palette[5] }, data: neg },
          ...(hasTotals
            ? [{ name: 'Total', type: 'bar' as const, stack: 'wf', itemStyle: { color: t.palette[0] }, data: totals }]
            : []),
        ],
      }
    }

    case 'treemap': {
      const nameKey = String(enc.name ?? enc.x ?? allKeys[0] ?? 'name')
      const valField = String(enc.value ?? enc.y ?? allKeys[1] ?? 'value')
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        legend: { show: false },
        series: [
          {
            type: 'treemap',
            roam: false,
            label: { show: true },
            data: rows.map((r) => ({
              name: String(r[nameKey] ?? ''),
              value: num(r[valField]),
              ...(Array.isArray(r.children) ? { children: r.children } : {}),
            })),
          },
        ],
      }
    }

    case 'sunburst': {
      const nameKey = String(enc.name ?? enc.x ?? allKeys[0] ?? 'name')
      const valField = String(enc.value ?? enc.y ?? allKeys[1] ?? 'value')
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        legend: { show: false },
        series: [
          {
            type: 'sunburst',
            radius: ['15%', '90%'],
            data: rows.map((r) => ({
              name: String(r[nameKey] ?? ''),
              value: num(r[valField]),
              ...(Array.isArray(r.children) ? { children: r.children } : {}),
            })),
          },
        ],
      }
    }

    case 'sankey': {
      const srcKey = String(enc.source ?? 'source')
      const tgtKey = String(enc.target ?? 'target')
      const valField = String(enc.value ?? 'value')
      const nodesSet = new Set<string>()
      const links = rows.map((r) => {
        const s = String(r[srcKey] ?? '')
        const d = String(r[tgtKey] ?? '')
        if (s) nodesSet.add(s)
        if (d) nodesSet.add(d)
        return { source: s, target: d, value: num(r[valField], 1) }
      })
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        legend: { show: false },
        series: [
          {
            type: 'sankey',
            emphasis: { focus: 'adjacency' },
            lineStyle: { color: 'source', curveness: 0.45 },
            label: { color: t.axisLabelColor },
            data: Array.from(nodesSet).map((name) => ({ name })),
            links,
          },
        ],
      }
    }

    case 'funnel': {
      const nameKey = String(enc.name ?? enc.x ?? allKeys[0] ?? 'name')
      const valField = String(enc.value ?? enc.y ?? allKeys[1] ?? 'value')
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        series: [
          {
            type: 'funnel',
            left: '10%',
            width: '80%',
            sort: 'descending',
            label: { show: true, position: 'inside' },
            data: rows.map((r) => ({ name: String(r[nameKey] ?? ''), value: num(r[valField]) })),
          },
        ],
      }
    }

    case 'scatter':
    case 'bubble': {
      const xField = String(enc.x ?? allKeys[0] ?? 'x')
      const yField = String(enc.y ?? allKeys[1] ?? 'y')
      const sizeKey = enc.size ? String(enc.size) : ''
      const labelKey = enc.label ? String(enc.label) : ''
      const sizes = sizeKey ? rows.map((r) => num(r[sizeKey], 1)) : []
      const maxSize = sizes.length ? Math.max(...sizes, 1) : 1
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        xAxis: { type: 'value', name: xField, axisLabel: { color: t.axisLabelColor }, splitLine: { lineStyle: { color: t.splitLineColor } } },
        yAxis: { type: 'value', name: yField, axisLabel: { color: t.axisLabelColor }, splitLine: { lineStyle: { color: t.splitLineColor } } },
        series: [
          {
            type: 'scatter',
            name: spec.title,
            data: rows.map((r) => ({
              value: [num(r[xField]), num(r[yField]), sizeKey ? num(r[sizeKey], 1) : 1],
              name: labelKey ? String(r[labelKey] ?? '') : undefined,
            })),
            symbolSize: (val: unknown) => {
              if (!sizeKey || spec.viz_type === 'scatter') return 10
              const arr = Array.isArray(val) ? val : []
              return 8 + (num(arr[2], 1) / maxSize) * 28
            },
          },
        ],
      }
    }

    case 'heatmap': {
      const xField = String(enc.x ?? allKeys[0] ?? 'x')
      const yField = String(enc.y ?? allKeys[1] ?? 'y')
      const vField = String(enc.value ?? allKeys[2] ?? 'value')
      const xs = Array.from(new Set(rows.map((r) => String(r[xField] ?? ''))))
      const ys = Array.from(new Set(rows.map((r) => String(r[yField] ?? ''))))
      const xi = new Map(xs.map((v, i) => [v, i]))
      const yi = new Map(ys.map((v, i) => [v, i]))
      const pts = rows.map((r) => [xi.get(String(r[xField] ?? '')) ?? 0, yi.get(String(r[yField] ?? '')) ?? 0, num(r[vField])])
      const vals = pts.map((p) => p[2])
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        legend: { show: false },
        xAxis: { type: 'category', data: xs, axisLabel: { color: t.axisLabelColor } },
        yAxis: { type: 'category', data: ys, axisLabel: { color: t.axisLabelColor } },
        visualMap: {
          min: Math.min(0, ...vals),
          max: Math.max(1, ...vals),
          orient: 'horizontal',
          left: 'center',
          bottom: 0,
          textStyle: { color: t.axisLabelColor },
          inRange: { color: dark ? ['#1E293B', '#0F766E', '#F59E0B'] : ['#F1F5F9', '#0F766E', '#B45309'] },
        },
        series: [{ type: 'heatmap', data: pts, label: { show: pts.length <= 40 } }],
      }
    }

    case 'boxplot': {
      const labelField = String(enc.x ?? allKeys[0] ?? 'group')
      const boxData = rows.map((r) => {
        if (Array.isArray(r.values) && r.values.length === 5) return r.values.map((v) => num(v))
        return [num(r.min), num(r.q1), num(r.median), num(r.q3), num(r.max)]
      })
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        xAxis: { type: 'category', data: rows.map((r) => String(r[labelField] ?? '')), axisLabel: { color: t.axisLabelColor } },
        yAxis: valAxis,
        series: [{ name: spec.title, type: 'boxplot', data: boxData }],
      }
    }

    case 'histogram': {
      const xField = String(enc.x ?? allKeys[0] ?? 'value')
      const values = rows.map((r) => num(r[xField])).filter((v) => Number.isFinite(v))
      const binCount = Math.min(12, Math.max(4, Math.round(Math.sqrt(values.length || 1))))
      const minV = values.length ? Math.min(...values) : 0
      const maxV = values.length ? Math.max(...values) : 1
      const step = maxV > minV ? (maxV - minV) / binCount : 1
      const counts = new Array<number>(binCount).fill(0)
      for (const v of values) {
        const idx = Math.min(binCount - 1, Math.floor((v - minV) / step))
        counts[idx] += 1
      }
      const labels = counts.map((_, i) => `${(minV + i * step).toFixed(0)}–${(minV + (i + 1) * step).toFixed(0)}`)
      return {
        ...common,
        xAxis: { type: 'category', data: labels, axisLabel: { color: t.axisLabelColor } },
        yAxis: valAxis,
        series: [{ name: 'Count', type: 'bar', barCategoryGap: '6%', data: counts }],
      }
    }

    case 'network_graph': {
      const nodesRaw = Array.isArray(opts.nodes) ? (opts.nodes as Record<string, unknown>[]) : []
      const linksRaw = Array.isArray(opts.links) ? (opts.links as Record<string, unknown>[]) : rows
      const srcKey = String(enc.source ?? 'source')
      const tgtKey = String(enc.target ?? 'target')
      const nodeNames = new Set<string>(nodesRaw.map((n) => String(n.name ?? n.label ?? '')))
      const links = linksRaw
        .filter((l) => l[srcKey] && l[tgtKey])
        .map((l) => {
          const s = String(l[srcKey])
          const d = String(l[tgtKey])
          nodeNames.add(s)
          nodeNames.add(d)
          return { source: s, target: d, value: l.relation ?? l.value ?? '' }
        })
      const nodes = Array.from(nodeNames)
        .filter(Boolean)
        .map((name) => ({ name, symbolSize: 28 }))
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        legend: { show: false },
        series: [
          {
            type: 'graph',
            layout: 'force',
            roam: true,
            label: { show: true, position: 'right', color: t.axisLabelColor },
            force: { repulsion: 160, edgeLength: [50, 120] },
            data: nodes,
            links,
            lineStyle: { color: t.axisLineColor, curveness: 0.15 },
          },
        ],
      }
    }

    case 'geo_choropleth': {
      const nameField = String(enc.region ?? enc.name ?? enc.x ?? allKeys[0] ?? 'name')
      const valField = String(enc.value ?? enc.y ?? allKeys[1] ?? 'value')
      const mapData = rows.map((r) => ({ name: String(r[nameField] ?? ''), value: num(r[valField]) }))
      const vals = mapData.map((d) => d.value)
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        legend: { show: false },
        visualMap: {
          min: Math.min(0, ...vals),
          max: Math.max(1, ...vals),
          left: 'left',
          bottom: 10,
          textStyle: { color: t.axisLabelColor },
          inRange: { color: dark ? ['#1E293B', '#0F766E', '#2DD4BF'] : ['#E2E8F0', '#0F766E', '#B45309'] },
        },
        series: [
          {
            name: spec.title,
            type: 'map',
            map: mapName,
            roam: true,
            emphasis: { label: { show: true } },
            data: mapData,
          },
        ],
      }
    }

    case 'geo_point_map': {
      const latKey = String(enc.lat ?? 'lat')
      const lonKey = String(enc.lon ?? 'lon')
      const valField = String(enc.value ?? 'value')
      const nameField = String(enc.name ?? 'name')
      return {
        ...common,
        tooltip: { ...t.tooltip, trigger: 'item' },
        legend: { show: false },
        geo: {
          map: mapName,
          roam: true,
          itemStyle: { areaColor: dark ? '#1E2730' : '#ECEAE4', borderColor: t.axisLineColor },
          emphasis: { itemStyle: { areaColor: dark ? '#2A3540' : '#DDD9D0' } },
        },
        series: [
          {
            type: 'effectScatter',
            coordinateSystem: 'geo',
            data: rows.map((r) => ({
              name: String(r[nameField] ?? ''),
              value: [num(r[lonKey]), num(r[latKey]), num(r[valField], 10)],
            })),
            symbolSize: (val: unknown) => {
              const arr = Array.isArray(val) ? val : []
              return Math.min(26, Math.max(6, Math.sqrt(Math.max(1, num(arr[2], 10))) * 2))
            },
          },
        ],
      }
    }

    case 'timeline_gantt': {
      const labelField = String(enc.task ?? enc.x ?? allKeys[0] ?? 'task')
      const startKey = String(enc.start ?? 'start')
      const endKey = String(enc.end ?? 'end')
      const tasks = rows.map((r) => String(r[labelField] ?? ''))
      const baseMs = rows.length ? Math.min(...rows.map((r) => Date.parse(String(r[startKey] ?? '')) || 0)) : 0
      const offsets = rows.map((r) => Math.max(0, ((Date.parse(String(r[startKey] ?? '')) || baseMs) - baseMs) / 86_400_000))
      const durations = rows.map((r) => {
        const s = Date.parse(String(r[startKey] ?? '')) || 0
        const e = Date.parse(String(r[endKey] ?? '')) || s + 86_400_000
        return Math.max(1, (e - s) / 86_400_000)
      })
      return {
        ...common,
        xAxis: { type: 'value', name: 'Days', axisLabel: { color: t.axisLabelColor }, splitLine: { lineStyle: { color: t.splitLineColor } } },
        yAxis: { type: 'category', data: tasks, axisLabel: { color: t.axisLabelColor } },
        series: [
          { name: 'Offset', type: 'bar', stack: 'gantt', itemStyle: { color: 'transparent' }, data: offsets },
          { name: 'Duration', type: 'bar', stack: 'gantt', itemStyle: { color: t.palette[0], borderRadius: 4 }, data: durations },
        ],
      }
    }

    default:
      return {
        ...common,
        xAxis: catAxis,
        yAxis: valAxis,
        series: [{ name: yKey, type: 'bar', data: rows.map((r) => num(r[yKey])) }],
      }
  }
}
