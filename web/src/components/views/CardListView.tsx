import { useState } from 'react'

import type { CardListItem, CardListSpec } from '../../api/types'
import { TONE_CLASSES } from '../../lib/tone'
import { useSheet } from '../../lib/sheet'
import { FieldList } from './FieldList'
import { TableView } from './TableView'

function ItemDetail({ item }: { item: CardListItem }) {
  return (
    <div className="space-y-3">
      {item.subtitle && <p className="text-sm text-slate-600">{item.subtitle}</p>}
      <FieldList fields={[...Object.entries(item.primary_fields), ...Object.entries(item.detail_fields)]} />
      {item.source_ids.length > 0 && (
        <div className="flex flex-wrap gap-1" data-testid="card-sources">
          {item.source_ids.map((id) => (
            <span key={id} className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-600" title={id}>
              {id.length > 24 ? `${id.slice(0, 22)}…` : id}
            </span>
          ))}
        </div>
      )}
    </div>
  )
}

/** Entity cards (title, status pill, ≤3 fields); tap opens every field and its sources in a sheet. */
export function CardListView({ spec }: { spec: CardListSpec }) {
  const sheet = useSheet()
  const [asTable, setAsTable] = useState(false)
  const fieldNames = [...new Set(spec.items.flatMap((item) => Object.keys(item.primary_fields)))]

  return (
    <div className="min-w-0">
      {spec.allow_table_toggle && (
        <div className="mb-1.5 flex justify-end">
          <button
            type="button"
            data-testid="card-list-toggle"
            className="min-h-9 rounded border border-slate-300 px-2.5 text-[11px] text-slate-700"
            onClick={() => setAsTable(!asTable)}
          >
            {asTable ? 'Card view' : 'Table view'}
          </button>
        </div>
      )}
      {asTable ? (
        <TableView
          columns={['Name', 'Status', ...fieldNames]}
          rows={spec.items.map((item) => [item.title, item.status_label, ...fieldNames.map((f) => item.primary_fields[f] ?? null)])}
        />
      ) : (
        <div className="grid grid-cols-1 gap-1.5 @xl:grid-cols-2" data-testid="card-list">
          {spec.items.map((item) => (
            <button
              key={item.id}
              type="button"
              data-testid="card-list-item"
              className="min-w-0 rounded-md border border-slate-200 px-3 py-2 text-left active:bg-slate-50"
              onClick={() => sheet.open(item.title, <ItemDetail item={item} />)}
            >
              <div className="flex items-center gap-2">
                <span className="min-w-0 flex-1 truncate text-sm font-medium text-slate-800">{item.title}</span>
                {item.status_label && (
                  <span className={`shrink-0 rounded px-1.5 text-[11px] ${TONE_CLASSES[item.status_tone]}`}>{item.status_label}</span>
                )}
              </div>
              {item.subtitle && <div className="truncate text-xs text-slate-500">{item.subtitle}</div>}
              <div className="mt-1 flex flex-wrap gap-x-3 text-xs text-slate-500">
                {Object.entries(item.primary_fields).map(([k, v]) => (
                  <span key={k} className="min-w-0 truncate">
                    {k}: <span className="text-slate-700">{v}</span>
                  </span>
                ))}
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
