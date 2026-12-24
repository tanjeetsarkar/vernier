import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { SheetContext, type SheetApi } from '../lib/sheet'

interface SheetState {
  title: string
  body: ReactNode
}

/**
 * Hosts the app's single sheet: a bottom sheet on phones and a right-side drawer from 768px.
 * Opening while one is open swaps the content instead of stacking. Browser Back, the X button,
 * Escape, and the backdrop all close it.
 */
export function SheetProvider({ children }: { children: ReactNode }) {
  const [sheet, setSheet] = useState<SheetState | null>(null)
  const pushed = useRef(false)

  const open = useCallback((title: string, body: ReactNode) => {
    if (!pushed.current) {
      window.history.pushState({ omniSheet: true }, '')
      pushed.current = true
    }
    setSheet({ title, body })
  }, [])

  const close = useCallback(() => {
    setSheet(null)
    if (pushed.current) {
      pushed.current = false
      window.history.back()
    }
  }, [])

  useEffect(() => {
    const onPop = () => {
      if (!pushed.current) return
      pushed.current = false
      setSheet(null)
    }
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

  useEffect(() => {
    if (!sheet) return
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && close()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [sheet, close])

  const api = useMemo<SheetApi>(() => ({ open, close }), [open, close])
  return (
    <SheetContext.Provider value={api}>
      {children}
      {sheet && (
        <div className="fixed inset-0 z-50" onClick={(e) => e.stopPropagation()}>
          <div className="absolute inset-0 bg-ink/30" onClick={close} data-testid="sheet-backdrop" />
          <section
            role="dialog"
            aria-modal="true"
            aria-label={sheet.title}
            data-testid="bottom-sheet"
            className="absolute inset-x-0 bottom-0 flex max-h-[85vh] flex-col rounded-t-2xl border border-border bg-surface text-ink shadow-xl md:inset-y-0 md:left-auto md:right-0 md:max-h-none md:w-[440px] md:rounded-none md:border-y-0 md:border-r-0"
          >
            <div className="mx-auto mt-2 h-1 w-10 rounded-full bg-border-strong md:hidden" />
            <header className="flex items-center gap-2 border-b border-border px-4 py-3">
              <h2 className="flex-1 truncate font-semibold text-ink">{sheet.title}</h2>
              <button
                type="button"
                aria-label="Close"
                data-testid="sheet-close"
                className="flex h-11 w-11 items-center justify-center rounded-full text-lg text-ink-muted hover:bg-surface-subtle"
                onClick={close}
              >
                ✕
              </button>
            </header>
            <div className="overflow-y-auto px-4 py-3">{sheet.body}</div>
          </section>
        </div>
      )}
    </SheetContext.Provider>
  )
}
