import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
  type RefObject,
  type WheelEvent,
} from 'react'

const DEFAULT_THRESHOLD_PX = 48
const SCROLL_UP_KEYS = new Set(['ArrowUp', 'PageUp', 'Home'])

export interface StickToBottomOptions {
  /** Distance from the bottom (in px) treated as pinned/at-bottom. */
  threshold?: number
  /** Changing this key re-pins to bottom (e.g. new run started or rail reopened). */
  pinKey?: string
}

export interface StickToBottomResult {
  scrollRef: RefObject<HTMLDivElement | null>
  contentRef: RefObject<HTMLDivElement | null>
  onScroll: () => void
  onWheel: (e: WheelEvent<HTMLDivElement>) => void
  onTouchStart: () => void
  onPointerDown: (e: PointerEvent<HTMLDivElement>) => void
  onKeyDown: (e: KeyboardEvent<HTMLDivElement>) => void
  isAtBottom: boolean
  scrollToBottom: (behavior?: ScrollBehavior) => void
}

function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}

/**
 * Industry-standard stick-to-bottom hook using `ResizeObserver` on an inner content
 * wrapper plus user-intent-gated directional `scrollTop` tracking.
 *
 * Layout shrinks (e.g. a live status bar disappearing for one frame before new content mounts)
 * can clamp `scrollTop` downward and emit a `scroll` event with zero user input; gating unpin
 * on genuine user scroll-up gestures (wheel up, touch, scrollbar pointerdown, or scroll-up keys)
 * prevents spurious detachment while honoring every real user scroll modality.
 */
export function useStickToBottom(options: StickToBottomOptions = {}): StickToBottomResult {
  const { threshold = DEFAULT_THRESHOLD_PX, pinKey = '' } = options
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const contentRef = useRef<HTMLDivElement | null>(null)
  const isPinnedRef = useRef(true)
  const lastScrollTopRef = useRef(0)
  const userScrollUpRef = useRef(false)
  const smoothScrollRef = useRef(false)
  const clearTimerRef = useRef<number | null>(null)
  const [isAtBottom, setIsAtBottom] = useState(true)

  const clearSmoothTimer = useCallback(() => {
    if (clearTimerRef.current !== null) {
      window.clearTimeout(clearTimerRef.current)
      clearTimerRef.current = null
    }
  }, [])

  const snapInstant = useCallback(() => {
    const el = scrollRef.current
    if (!el || el.clientHeight === 0) return
    clearSmoothTimer()
    smoothScrollRef.current = false
    userScrollUpRef.current = false
    el.scrollTop = Math.max(0, el.scrollHeight - el.clientHeight)
    lastScrollTopRef.current = el.scrollTop
  }, [clearSmoothTimer])

  const applyScrollBottom = useCallback(
    (behavior: ScrollBehavior = 'auto') => {
      const el = scrollRef.current
      if (!el || el.clientHeight === 0) return
      const effective: ScrollBehavior =
        behavior === 'smooth' && prefersReducedMotion() ? 'auto' : behavior
      isPinnedRef.current = true
      userScrollUpRef.current = false
      setIsAtBottom((prev) => (prev ? prev : true))
      if (effective === 'smooth' && typeof el.scrollTo === 'function') {
        clearSmoothTimer()
        smoothScrollRef.current = true
        el.scrollTo({ top: Math.max(0, el.scrollHeight - el.clientHeight), behavior: 'smooth' })
        clearTimerRef.current = window.setTimeout(() => {
          smoothScrollRef.current = false
          clearTimerRef.current = null
        }, 450)
      } else {
        snapInstant()
      }
    },
    [clearSmoothTimer, snapInstant],
  )

  const scrollToBottom = useCallback(
    (behavior: ScrollBehavior = 'smooth') => {
      applyScrollBottom(behavior)
    },
    [applyScrollBottom],
  )

  const markUserScrollUp = useCallback(() => {
    clearSmoothTimer()
    smoothScrollRef.current = false
    userScrollUpRef.current = true
  }, [clearSmoothTimer])

  const onWheel = useCallback(
    (e: WheelEvent<HTMLDivElement>) => {
      if (e.deltaY < 0) markUserScrollUp()
    },
    [markUserScrollUp],
  )

  const onTouchStart = useCallback(() => {
    markUserScrollUp()
  }, [markUserScrollUp])

  const onPointerDown = useCallback(
    (e: PointerEvent<HTMLDivElement>) => {
      // Clicking the scroll container itself targets the scrollbar thumb or track.
      if (e.target === e.currentTarget) markUserScrollUp()
    },
    [markUserScrollUp],
  )

  const onKeyDown = useCallback(
    (e: KeyboardEvent<HTMLDivElement>) => {
      if (SCROLL_UP_KEYS.has(e.key) || (e.key === ' ' && e.shiftKey)) markUserScrollUp()
    },
    [markUserScrollUp],
  )

  const onScroll = useCallback(() => {
    const el = scrollRef.current
    if (!el || el.clientHeight === 0) return
    const current = el.scrollTop
    const prev = lastScrollTopRef.current
    const distance = el.scrollHeight - current - el.clientHeight
    lastScrollTopRef.current = current

    if (distance <= threshold) {
      isPinnedRef.current = true
      if (distance <= 2) {
        clearSmoothTimer()
        smoothScrollRef.current = false
        userScrollUpRef.current = false
      }
      setIsAtBottom((v) => (v ? v : true))
      return
    }
    if (!smoothScrollRef.current && userScrollUpRef.current && current < prev - 1) {
      isPinnedRef.current = false
      setIsAtBottom((v) => (v ? false : v))
    }
  }, [threshold, clearSmoothTimer])

  useEffect(() => {
    isPinnedRef.current = true
    userScrollUpRef.current = false
    const raf = window.requestAnimationFrame(() => applyScrollBottom('auto'))
    return () => window.cancelAnimationFrame(raf)
  }, [pinKey, applyScrollBottom])

  useEffect(() => {
    const content = contentRef.current
    if (!content || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => {
      if (!isPinnedRef.current) return
      snapInstant()
    })
    observer.observe(content)
    return () => observer.disconnect()
  }, [pinKey, snapInstant])

  useEffect(() => clearSmoothTimer, [clearSmoothTimer])

  return {
    scrollRef,
    contentRef,
    onScroll,
    onWheel,
    onTouchStart,
    onPointerDown,
    onKeyDown,
    isAtBottom,
    scrollToBottom,
  }
}
