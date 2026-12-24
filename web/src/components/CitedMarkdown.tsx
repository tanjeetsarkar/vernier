import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import Markdown from 'react-markdown'

import type { Citation, ExecutionProvenance } from '../api/types'
import { linkCitations } from '../lib/citations'
import { passageFor } from '../lib/provenance'
import { useSheet } from '../lib/sheet'
import { useIsMobile } from '../lib/useMediaQuery'
import { PassageCard } from './TrustDrawer'

const KIND_ICON: Record<string, string> = { doc: '📄', ds: '🗂️', viz: '📊', dec: '✅' }

interface Props {
  text: string
  citations?: Citation[]
  unverified?: string[]
  provenance?: ExecutionProvenance | null
}

interface DetailProps {
  n: number
  citations: Citation[]
  provenance: ExecutionProvenance | null
}

function CitationDetail({ n, citations, provenance }: DetailProps) {
  const cite = citations[n - 1]
  const passage = passageFor(provenance, citations, n)
  if (passage) return <PassageCard passage={passage} />
  return (
    <div className="text-xs text-ink-muted" data-testid="no-passage">
      <p className="font-medium text-ink">
        [{n}] {KIND_ICON[cite.id.split('_')[0]]} {cite.title}
      </p>
      <p className="mt-1">No verbatim passage was retrieved for this source in this run.</p>
      {cite.source_uri && /^https?:\/\//.test(cite.source_uri) && (
        <a href={cite.source_uri} target="_blank" rel="noreferrer" className="text-brand underline">
          Open source
        </a>
      )}
    </div>
  )
}

/** Markdown whose evidence IDs become numbered [N] pills that open the exact retrieved passage. */
export function CitedMarkdown({ text, citations = [], unverified = [], provenance = null }: Props) {
  const index = new Map(citations.map((c, i) => [c.id, i + 1]))
  const mobile = useIsMobile()
  const sheet = useSheet()
  const [popover, setPopover] = useState<{ n: number; top: number; left: number } | null>(null)

  useEffect(() => {
    if (!popover) return
    const close = () => setPopover(null)
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && close()
    const raf = window.requestAnimationFrame(() => {
      window.addEventListener('scroll', close, true)
      window.addEventListener('resize', close)
    })
    window.addEventListener('keydown', onKey)
    return () => {
      window.cancelAnimationFrame(raf)
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
      window.removeEventListener('keydown', onKey)
    }
  }, [popover])

  const show = (n: number, anchor: HTMLElement) => {
    if (mobile) {
      sheet.open(`Source [${n}]`, <CitationDetail n={n} citations={citations} provenance={provenance} />)
      return
    }
    if (popover?.n === n) {
      setPopover(null)
      return
    }
    const rect = anchor.getBoundingClientRect()
    setPopover({ n, top: rect.bottom + 4, left: Math.max(8, Math.min(rect.left, window.innerWidth - 344)) })
  }

  return (
    <div className="prose-sm max-w-none text-ink [&_li]:ml-5 [&_ol]:list-decimal [&_p]:my-1.5 [&_ul]:list-disc">
      {citations.length > 0 && (
        <div className="mb-1 flex flex-wrap gap-1" data-testid="source-badges">
          {citations.map((c, i) => (
            <button
              key={c.id}
              type="button"
              data-testid="source-badge"
              title={c.source_uri ?? c.id}
              className="inline-flex max-w-full items-center gap-1 overflow-hidden rounded-full bg-surface px-2 py-0.5 text-[11px] text-ink-muted ring-1 ring-border hover:ring-brand"
              onClick={(e) => {
                e.stopPropagation()
                show(i + 1, e.currentTarget)
              }}
            >
              <span className="shrink-0 font-semibold text-brand">[{i + 1}]</span>
              <span className="shrink-0">{KIND_ICON[c.id.split('_')[0]]}</span>
              <span className="truncate">{c.title}</span>
            </button>
          ))}
        </div>
      )}
      <Markdown
        components={{
          a: ({ href, children }) => {
            if (href?.startsWith('#cite-')) {
              const id = href.slice(6)
              const n = index.get(id)
              if (!n)
                return (
                  <span className="mx-0.5 rounded bg-surface-subtle px-1 text-xs text-ink-subtle" title={id}>
                    source
                  </span>
                )
              return (
                <button
                  type="button"
                  data-testid="citation"
                  data-index={n}
                  aria-label={`Source ${n}: ${citations[n - 1].title}`}
                  className="mx-0.5 rounded-full bg-brand-soft px-1.5 py-0.5 text-xs font-semibold text-brand ring-1 ring-brand/30 hover:bg-brand-soft/80"
                  onClick={(e) => {
                    e.stopPropagation()
                    show(n, e.currentTarget)
                  }}
                >
                  [{n}]
                </button>
              )
            }
            return (
              <a href={href} target="_blank" rel="noreferrer" className="text-brand underline">
                {children}
              </a>
            )
          },
        }}
      >
        {linkCitations(text)}
      </Markdown>
      {unverified.length > 0 && (
        <p className="mt-2 text-xs text-warn">
          {unverified.length} cited ID(s) were not observed in this run and were marked unverified.
        </p>
      )}
      {popover &&
        createPortal(
          <div
            role="dialog"
            aria-label={`Source ${popover.n}`}
            data-testid="citation-popover"
            className="fixed z-40 w-[21rem] rounded-[var(--radius-card)] border border-border bg-surface p-2.5 shadow-lg"
            style={{ top: popover.top, left: popover.left }}
            onClick={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              aria-label="Close"
              className="float-right ml-1 h-6 w-6 rounded text-ink-subtle hover:bg-surface-subtle"
              onClick={() => setPopover(null)}
            >
              ✕
            </button>
            <CitationDetail n={popover.n} citations={citations} provenance={provenance} />
          </div>,
          document.body,
        )}
    </div>
  )
}
