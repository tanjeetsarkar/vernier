import type { AnomalyCardSpec } from '../../api/types'
import { Sparkline } from './Sparkline'

const SEVERITY: Record<AnomalyCardSpec['severity'], { border: string; pill: string; label: string }> = {
  info: { border: 'border-l-sky-400', pill: 'bg-sky-50 text-sky-700', label: 'Info' },
  warning: { border: 'border-l-amber-400', pill: 'bg-amber-50 text-amber-800', label: 'Warning' },
  critical: { border: 'border-l-rose-500', pill: 'bg-rose-50 text-rose-700', label: 'Critical' },
}

/** One flagged deviation: observed vs expected, a trend, and a follow-up question chip. */
export function AnomalyCardView({ spec, onAsk }: { spec: AnomalyCardSpec; onAsk?: (prompt: string) => void }) {
  const sev = SEVERITY[spec.severity]
  return (
    <div className={`rounded-md border border-l-4 border-slate-200 ${sev.border} px-3 py-2`} data-testid="anomaly-card" data-severity={spec.severity}>
      <div className="flex items-start gap-2">
        <p className="min-w-0 flex-1 font-semibold text-slate-900">{spec.headline}</p>
        <span className={`shrink-0 rounded px-1.5 text-[11px] ${sev.pill}`}>{sev.label}</span>
      </div>
      {(spec.observed_value || spec.expected_range) && (
        <div className="mt-1 flex flex-wrap gap-x-4 text-xs text-slate-500">
          {spec.metric_label && <span className="text-slate-600">{spec.metric_label}</span>}
          {spec.observed_value && (
            <span>
              Observed <span className="font-mono font-semibold text-slate-800">{spec.observed_value}</span>
            </span>
          )}
          {spec.expected_range && (
            <span>
              Expected <span className="font-mono text-slate-700">{spec.expected_range}</span>
            </span>
          )}
        </div>
      )}
      {spec.sparkline.length > 1 && (
        <div className="mt-1.5 text-slate-400">
          <Sparkline values={spec.sparkline} className="h-8 w-full" />
        </div>
      )}
      <p className="mt-1.5 text-sm text-slate-700">{spec.explanation}</p>
      {spec.suggested_prompt && onAsk && (
        <button
          type="button"
          data-testid="suggested-prompt"
          className="mt-2 min-h-9 rounded-full border border-indigo-200 bg-indigo-50 px-3 text-left text-xs text-indigo-700"
          onClick={() => onAsk(spec.suggested_prompt ?? '')}
        >
          Ask: {spec.suggested_prompt}
        </button>
      )}
    </div>
  )
}
