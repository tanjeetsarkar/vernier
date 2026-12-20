import type { KpiItem } from '../../api/types'
import { TONE_CLASSES } from '../../lib/tone'
import { Sparkline } from './Sparkline'

/** Headline numbers: big value, delta pill, monochrome sparkline; colour is reserved for tone. */
export function KpiStripView({ items }: { items: KpiItem[] }) {
  return (
    <div className="grid grid-cols-2 gap-2 @lg:grid-cols-4" data-testid="kpi-strip">
      {items.map((item) => (
        <div key={item.label} className="min-w-0 rounded-md border border-slate-200 px-2.5 py-2" data-testid="kpi-item">
          <div className="line-clamp-2 text-[11px] uppercase tracking-wide break-words text-slate-500" title={item.label}>
            {item.label}
          </div>
          <div className="text-base font-semibold leading-tight break-words text-slate-900" title={item.value}>
            {item.value}
          </div>
          {item.delta_label && (
            <span className={`mt-0.5 inline-block rounded px-1.5 text-[11px] ${TONE_CLASSES[item.status]}`}>
              {item.delta_label}
            </span>
          )}
          {item.sparkline.length > 1 && (
            <div className="mt-1 text-slate-400">
              <Sparkline values={item.sparkline} />
            </div>
          )}
          {item.meaning && <div className="mt-0.5 line-clamp-2 text-[11px] text-slate-400">{item.meaning}</div>}
        </div>
      ))}
    </div>
  )
}
