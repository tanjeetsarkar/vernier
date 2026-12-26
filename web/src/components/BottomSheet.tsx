import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode, type TouchEvent } from 'react'

import { SheetContext, type SheetApi } from '../lib/sheet'

interface SheetState {
  title: string
  body: ReactNode
}

const SNAP_POINTS = [18, 55, 92] as const
type SnapPoint = (typeof SNAP_POINTS)[number]

function nearestSnap(visibleVh: number): SnapPoint {
  let best: SnapPoint = SNAP_POINTS[0]
  let bestDist = Math.abs(visibleVh - best)
  for (const point of SNAP_POINTS) {
    const dist = Math.abs(visibleVh - point)
    if (dist < bestDist) {
      best = point
      bestDist = dist
    }
  }
  return best
}

function nextSnap(current: SnapPoint): SnapPoint {
  if (current === 55) return 92
  if (current === 92) return 18
  return 55
}

/**
 * Hosts the app's single sheet: a 3-snap-point bottom sheet on phones (18% / 55% / 92%)
 * and a right-side drawer from 768px. Opening while one is open swaps the content instead
 * of stacking. Browser Back, the X button, Escape, swipe-down, and the backdrop all close it.
 */
export function SheetProvider({ children }: { children: ReactNode }) {
  const [sheet, setSheet] = useState<SheetState | null>(null)
  const [snap, setSnap] = useState<SnapPoint>(55)
  const [dragVh, setDragVh] = useState<number | null>(null)
  const pushed = useRef(false)
  const touchStartY = useRef<number | null>(null)

  const open = useCallback((title: string, body: ReactNode) => {
    if (!pushed.current) {
      window.history.pushState({ omniSheet: true }, '')
      pushed.current = true
    }
    setSnap(55)
    setDragVh(null)
    setSheet({ title, body })
  }, [])

  const close = useCallback(() => {
    setSheet(null)
    setDragVh(null)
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
      setDragVh(null)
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

  const onTouchStart = (e: TouchEvent) => {
    touchStartY.current = e.touches[0]?.clientY ?? null
  }

  const onTouchMove = (e: TouchEvent) => {
    if (touchStartY.current === null) return
    const currentY = e.touches[0]?.clientY ?? touchStartY.current
    const vh = Math.max(window.innerHeight || 800, 1)
    setDragVh(((currentY - touchStartY.current) / vh) * 100)
  }

  const onTouchEnd = () => {
    if (touchStartY.current === null) return
    const delta = dragVh ?? 0
    touchStartY.current = null
    setDragVh(null)
    if (Math.abs(delta) < 1) return
    const visibleVh = snap - delta
    if (visibleVh < 10) close()
    else setSnap(nearestSnap(visibleVh))
  }

  const offsetVh = Math.max(0, Math.min(92, 92 - snap + (dragVh ?? 0)))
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
            data-snap-point={snap}
            style={
              {
                transform: `translateY(${offsetVh}vh)`,
                '--sheet-offset-vh': `${offsetVh}vh`,
              } as CSSProperties
            }
            className={`${
              dragVh === null ? 'v-sheet-snap' : ''
            } absolute inset-x-0 bottom-0 flex h-[92vh] flex-col rounded-t-2xl border border-border bg-surface text-ink shadow-xl md:inset-y-0 md:left-auto md:right-0 md:h-auto md:w-[440px] md:!transform-none md:rounded-none md:border-y-0 md:border-r-0`}
          >
            <button
              type="button"
              aria-label={`Resize panel (${snap}% height)`}
              data-testid="sheet-handle"
              onClick={() => setSnap((s) => nextSnap(s))}
              onTouchStart={onTouchStart}
              onTouchMove={onTouchMove}
              onTouchEnd={onTouchEnd}
              className="mx-auto flex w-full shrink-0 touch-none items-center justify-center py-2 md:hidden"
            >
              <span className="h-1 w-10 rounded-full bg-border-strong" />
            </button>
            <header
              onTouchStart={onTouchStart}
              onTouchMove={onTouchMove}
              onTouchEnd={onTouchEnd}
              className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-3 md:touch-auto"
            >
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
            <div className="min-h-0 flex-1 overflow-y-auto px-4 pt-3 pb-[calc(var(--sheet-offset-vh)+env(safe-area-inset-bottom)+1rem)] md:py-3">
              {sheet.body}
            </div>
          </section>
        </div>
      )}
    </SheetContext.Provider>
  )
}
