import { showValue } from '../../lib/format'

/** Label/value pairs for detail sheets; long values wrap instead of widening the sheet. */
export function FieldList({ fields }: { fields: [string, unknown][] }) {
  return (
    <dl className="divide-y divide-slate-100 text-sm" data-testid="field-list">
      {fields.map(([label, value]) => (
        <div key={label} className="flex gap-3 py-1.5">
          <dt className="w-2/5 shrink-0 text-slate-500">{label}</dt>
          <dd className="min-w-0 font-mono break-words text-slate-800">{showValue(value)}</dd>
        </div>
      ))}
    </dl>
  )
}
