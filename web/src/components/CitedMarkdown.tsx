import Markdown from 'react-markdown'

import type { Citation } from '../api/types'
import { linkCitations } from '../lib/citations'

const KIND_ICON: Record<string, string> = { doc: '📄', ds: '🗂️', viz: '📊', dec: '✅' }

interface Props {
  text: string
  citations?: Citation[]
  unverified?: string[]
}

export function CitedMarkdown({ text, citations = [], unverified = [] }: Props) {
  const byId = new Map(citations.map((c) => [c.id, c]))
  return (
    <div className="prose-sm max-w-none text-slate-800 [&_li]:ml-5 [&_ol]:list-decimal [&_p]:my-1.5 [&_ul]:list-disc">
      <Markdown
        components={{
          a: ({ href, children }) => {
            if (href?.startsWith('#cite-')) {
              const id = href.slice(6)
              const cite = byId.get(id)
              const label = cite?.title || id.slice(0, 12)
              return (
                <a
                  href={cite?.source_uri ?? undefined}
                  target="_blank"
                  rel="noreferrer"
                  title={cite?.source_uri ?? id}
                  data-testid="citation"
                  className="mx-0.5 inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-xs font-medium text-sky-700 no-underline ring-1 ring-sky-200"
                >
                  {KIND_ICON[id.split('_')[0]]} {label}
                </a>
              )
            }
            return (
              <a href={href} target="_blank" rel="noreferrer" className="text-sky-700 underline">
                {children}
              </a>
            )
          },
        }}
      >
        {linkCitations(text)}
      </Markdown>
      {unverified.length > 0 && (
        <p className="mt-2 text-xs text-amber-700">
          ⚠️ {unverified.length} cited ID(s) were not observed in this run and were marked unverified.
        </p>
      )}
    </div>
  )
}
