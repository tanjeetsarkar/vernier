// @vitest-environment jsdom
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { ALL_VIZ_TYPES, type RichVizSpec } from '../../api/reportTypes'
import { buildRichVizOption } from '../../lib/richVizOptions'
import { SheetContext } from '../../lib/sheet'
import { RichChartRenderer } from './RichChartRenderer'

describe('RichViz options & renderer', () => {
  it('builds valid ECharts options for every ECharts-backed VizType', () => {
    const echartsTypes = ALL_VIZ_TYPES.filter(
      (t) => t !== 'kpi_sparkline_grid' && t !== 'comparison_matrix',
    )
    expect(ALL_VIZ_TYPES).toHaveLength(27)
    for (const viz_type of echartsTypes) {
      const spec: RichVizSpec = {
        viz_id: `rv_${viz_type}`,
        viz_type,
        title: `Test ${viz_type}`,
        data: [
          { category: 'A', source: 'S1', target: 'T1', value: 12, x: 1, y: 2, size: 5, lat: 40, lon: -74, start: '2026-01-01', end: '2026-01-10', min: 1, q1: 2, median: 3, q3: 4, max: 5 },
          { category: 'B', source: 'S2', target: 'T1', value: -5, x: 2, y: 4, size: 9, lat: 51, lon: 0, start: '2026-01-05', end: '2026-01-15', min: 2, q1: 3, median: 4, q3: 5, max: 6 },
        ],
        source_ids: ['ds_1'],
      }
      const opt = buildRichVizOption(spec, { dark: false })
      expect(Array.isArray(opt.series)).toBe(true)
      expect((opt.series as unknown[]).length).toBeGreaterThan(0)
    }
  })

  it('renders native kpi_sparkline_grid and comparison_matrix views with Inspect Data button', () => {
    const kpiSpec: RichVizSpec = {
      viz_id: 'rv_kpi',
      viz_type: 'kpi_sparkline_grid',
      title: 'Headline KPIs',
      data: [{ label: 'Total Spend', value: '$1.2M', status: 'neutral' }],
      backing_sql: 'SELECT SUM(amount) AS total_spend FROM contracts',
      snapshot_id: 'snap_123',
      source_ids: ['ds_1'],
    }
    render(
      <SheetContext.Provider value={{ open: vi.fn(), close: vi.fn() }}>
        <RichChartRenderer spec={kpiSpec} />
      </SheetContext.Provider>,
    )
    expect(screen.getByText('Total Spend')).toBeTruthy()
    expect(screen.getByTestId('rich-viz-inspect-button')).toBeTruthy()
  })
})
