import { useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import Markdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'

import type { Citation, ExecutionProvenance } from '../api/types'
import { linkCitations } from '../lib/citations'
import { passageFor } from '../lib/provenance'
import { useSheet } from '../lib/sheet'
import { useIsMobile } from '../lib/useMediaQuery'
import { PassageCard } from './TrustDrawer'

const KIND_ICON: Record<string, string> = { doc: '📄', ds: '🗂️', viz: '📊', dec: '✅' }
const REMARK_PLUGINS = [remarkGfm]
const ALIGN_CLASS: Record<string, string> = {
  left: 'text-left',
  center: 'text-center',
  right: 'text-right',
}

const STATIC_COMPONENTS: Components = {
  h1: ({ id, children }) => <h1 id={id} className="mt-3 mb-1.5 text-base font-semibold text-ink first:mt-0">{children}</h1>,
  h2: ({ id, children }) => <h2 id={id} className="mt-3 mb-1 text-[15px] font-semibold text-ink first:mt-0">{children}</h2>,
  h3: ({ id, children }) => <h3 id={id} className="mt-2.5 mb-1 text-sm font-semibold text-ink first:mt-0">{children}</h3>,
  h4: ({ id, children }) => (
    <h4 id={id} className="mt-2 mb-1 text-xs font-semibold uppercase tracking-wide text-ink-muted first:mt-0">{children}</h4>
  ),
  h5: ({ id, children }) => <h5 id={id} className="mt-2 mb-0.5 text-xs font-semibold text-ink-muted first:mt-0">{children}</h5>,
  h6: ({ id, children }) => <h6 id={id} className="mt-2 mb-0.5 text-xs font-semibold text-ink-subtle first:mt-0">{children}</h6>,
  p: ({ children }) => <p className="my-1.5 first:mt-0 last:mb-0">{children}</p>,
  ul: ({ className, children }) => (
    <ul className={className?.includes('contains-task-list') ? 'my-1.5 list-none space-y-1 pl-0.5' : 'my-1.5 list-disc space-y-0.5 pl-5'}>
      {children}
    </ul>
  ),
  ol: ({ start, children }) => <ol start={start} className="my-1.5 list-decimal space-y-0.5 pl-5">{children}</ol>,
  li: ({ id, className, children }) => <li id={id} className={className?.includes('task-list-item') ? 'list-none' : undefined}>{children}</li>,
  input: ({ type, checked, disabled }) =>
    type === 'checkbox' ? (
      <input type="checkbox" checked={Boolean(checked)} disabled={disabled} readOnly className="mr-1.5 align-middle accent-brand" />
    ) : null,
  blockquote: ({ children }) => <blockquote className="my-2 border-l-2 border-border-strong pl-3 text-ink-muted">{children}</blockquote>,
  hr: () => <hr className="my-3 border-0 border-t border-border" />,
  pre: ({ children }) => (
    <pre className="my-2 max-w-full overflow-x-auto rounded-[var(--radius-control)] border border-border bg-surface-subtle p-2.5 font-mono text-xs leading-normal text-ink [&_code]:rounded-none [&_code]:bg-transparent [&_code]:p-0 [&_code]:text-inherit">
      {children}
    </pre>
  ),
  code: ({ className, children }) => (
    <code className={`rounded bg-surface-subtle px-1 py-0.5 font-mono text-[0.85em] text-ink ${className ?? ''}`}>{children}</code>
  ),
  strong: ({ children }) => <strong className="font-semibold text-ink">{children}</strong>,
  del: ({ children }) => <del className="text-ink-muted line-through">{children}</del>,
  img: ({ src, alt, title }) => (
    <img src={src} alt={alt ?? ''} title={title} className="my-2 max-w-full rounded-[var(--radius-control)] border border-border" />
  ),
  table: ({ children }) => (
    <div
      className="my-2.5 w-full max-w-full overflow-x-auto rounded-[var(--radius-control)] border border-border bg-surface"
      data-testid="markdown-table-wrap"
    >
      <table className="w-full border-collapse text-left text-xs leading-snug text-ink">{children}</table>
    </div>
  ),
  thead: ({ children }) => <thead className="border-b border-border bg-surface-subtle text-ink">{children}</thead>,
  tbody: ({ children }) => <tbody className="divide-y divide-border [&>tr:nth-child(even)]:bg-surface-subtle/35">{children}</tbody>,
  th: ({ align, style, colSpan, rowSpan, children }) => (
    <th
      colSpan={colSpan}
      rowSpan={rowSpan}
      className={`px-2.5 py-1.5 align-bottom font-semibold text-ink ${ALIGN_CLASS[style?.textAlign ?? align ?? ''] ?? 'text-left'}`}
    >
      {children}
    </th>
  ),
  td: ({ align, style, colSpan, rowSpan, children }) => (
    <td
      colSpan={colSpan}
      rowSpan={rowSpan}
      className={`px-2.5 py-1.5 align-top text-ink tabular-nums ${ALIGN_CLASS[style?.textAlign ?? align ?? ''] ?? 'text-left'}`}
    >
      {children}
    </td>
  ),
  section: ({ id, className, children, ...props }) => {
    const isFootnotes = 'data-footnotes' in props
    return (
      <section
        id={id}
        className={isFootnotes ? 'mt-3 border-t border-border pt-2 text-xs text-ink-muted' : className}
        data-footnotes={isFootnotes ? '' : undefined}
      >
        {children}
      </section>
    )
  },
}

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

  const linkedText = useMemo(() => linkCitations(text), [text])

  return (
    <div className="min-w-0 max-w-none break-words text-sm leading-relaxed text-ink">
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
        remarkPlugins={REMARK_PLUGINS}
        components={{
          ...STATIC_COMPONENTS,
          a: ({ id: anchorId, href, children }) => {
            if (href?.startsWith('#cite-')) {
              const id = href.slice(6)
              const n = index.get(id)
              if (!n)
                return (
                  <span className="mx-0.5 whitespace-nowrap rounded bg-surface-subtle px-1 text-xs text-ink-subtle" title={id}>
                    source
                  </span>
                )
              return (
                <button
                  type="button"
                  data-testid="citation"
                  data-index={n}
                  aria-label={`Source ${n}: ${citations[n - 1].title}`}
                  className="mx-0.5 whitespace-nowrap rounded-full bg-brand-soft px-1.5 py-0.5 text-xs font-semibold text-brand ring-1 ring-brand/30 hover:bg-brand-soft/80"
                  onClick={(e) => {
                    e.stopPropagation()
                    show(n, e.currentTarget)
                  }}
                >
                  [{n}]
                </button>
              )
            }
            const external = Boolean(href && /^https?:\/\//.test(href))
            return (
              <a
                id={anchorId}
                href={href}
                target={external ? '_blank' : undefined}
                rel={external ? 'noreferrer' : undefined}
                className="break-words text-brand underline underline-offset-2 hover:text-brand-hover"
              >
                {children}
              </a>
            )
          },
        }}
      >
        {linkedText}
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
