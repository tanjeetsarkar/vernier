export const VERNIER_CHART_COLORS = [
  '#0F766E', // Precision Teal (Primary)
  '#B45309', // Caliper Brass (Comparison)
  '#2563EB', // Cobalt Ink
  '#64748B', // Slate Steel
  '#059669', // Emerald Metric
  '#DC2626', // Alert Vermilion
] as const

export const VERNIER_CHART_COLORS_DARK = [
  '#2DD4BF', // Teal (Dark)
  '#F59E0B', // Brass (Dark)
  '#60A5FA', // Cobalt (Dark)
  '#94A3B8', // Slate (Dark)
  '#34D399', // Emerald (Dark)
  '#F87171', // Vermilion (Dark)
] as const

export const VERNIER_ECHARTS_BASE = {
  color: VERNIER_CHART_COLORS,
  backgroundColor: 'transparent',
  textStyle: { fontFamily: 'Plus Jakarta Sans, Inter, sans-serif' },
  grid: { left: 48, right: 20, top: 36, bottom: 36, containLabel: true },
  tooltip: {
    trigger: 'axis',
    backgroundColor: '#18181B',
    borderColor: '#2A3540',
    textStyle: { color: '#FAF9F6', fontSize: 12 },
  },
}

interface ChartLayoutOpts {
  compact: boolean
  chips: boolean
  scrub: boolean
  hasCategories: boolean
  dark: boolean
}

function asObject(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

/** Merge backend ECharts option with Vernier palette, typography, and light/dark axis contrast. */
export function buildChartOption(
  option: Record<string, unknown>,
  { compact, chips, scrub, hasCategories, dark }: ChartLayoutOpts,
): Record<string, unknown> {
  const axisLabelColor = dark ? '#A1A1AA' : '#52525B'
  const axisLineColor = dark ? '#2A3540' : '#E5E2DC'
  const splitLineColor = dark ? '#1E2730' : '#F3F1EC'
  const palette = dark ? VERNIER_CHART_COLORS_DARK : VERNIER_CHART_COLORS
  const legendColor = dark ? '#A1A1AA' : '#52525B'

  const baseTooltip = {
    ...VERNIER_ECHARTS_BASE.tooltip,
    ...asObject(option.tooltip),
    confine: true,
    triggerOn: 'mousemove|click',
  }
  const grid = compact
    ? { left: 52, right: 12, top: 16, bottom: 28 }
    : { ...VERNIER_ECHARTS_BASE.grid, bottom: chips ? 42 : 66 }

  const rawXAxis = asObject(option.xAxis)
  const rawYAxis = asObject(option.yAxis)
  const hasCartesian = option.xAxis !== undefined || option.yAxis !== undefined

  return {
    ...VERNIER_ECHARTS_BASE,
    color: option.color ?? palette,
    textStyle: {
      ...VERNIER_ECHARTS_BASE.textStyle,
      color: axisLabelColor,
    },
    grid,
    ...option,
    ...(hasCartesian
      ? {
          xAxis: {
            ...rawXAxis,
            ...(compact && hasCategories
              ? { name: '' }
              : rawXAxis.name
                ? { nameLocation: 'middle', nameGap: 28 }
                : {}),
            axisLabel: { color: axisLabelColor, ...asObject(rawXAxis.axisLabel) },
            axisLine: { lineStyle: { color: axisLineColor }, ...asObject(rawXAxis.axisLine) },
            nameTextStyle: { color: axisLabelColor, ...asObject(rawXAxis.nameTextStyle) },
          },
          yAxis: {
            ...rawYAxis,
            axisLabel: { color: axisLabelColor, ...asObject(rawYAxis.axisLabel) },
            splitLine: { lineStyle: { color: splitLineColor }, ...asObject(rawYAxis.splitLine) },
            nameTextStyle: { color: axisLabelColor, ...asObject(rawYAxis.nameTextStyle) },
          },
        }
      : {}),
    tooltip: scrub
      ? { ...baseTooltip, showContent: false, axisPointer: { type: 'line' } }
      : baseTooltip,
    legend:
      chips || compact
        ? { show: false }
        : {
            textStyle: { color: legendColor },
            ...asObject(option.legend),
          },
  }
}
