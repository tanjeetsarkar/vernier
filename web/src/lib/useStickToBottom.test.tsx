// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useStickToBottom } from './useStickToBottom'

let resizeCallback: ResizeObserverCallback | null = null

class MockResizeObserver {
  constructor(cb: ResizeObserverCallback) {
    resizeCallback = cb
  }
  observe() {}
  unobserve() {}
  disconnect() {
    resizeCallback = null
  }
}

function setMetrics(
  el: HTMLDivElement,
  metrics: { scrollHeight: number; clientHeight: number; scrollTop: number },
) {
  Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => metrics.scrollHeight })
  Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => metrics.clientHeight })
  Object.defineProperty(el, 'scrollTop', {
    configurable: true,
    get: () => metrics.scrollTop,
    set: (v: number) => {
      metrics.scrollTop = v
    },
  })
}

function Harness({ pinKey = '1' }: { pinKey?: string }) {
  const s = useStickToBottom({ pinKey, threshold: 48 })
  return (
    <div>
      <div
        ref={s.scrollRef}
        onScroll={s.onScroll}
        onWheel={s.onWheel}
        onTouchStart={s.onTouchStart}
        onPointerDown={s.onPointerDown}
        onKeyDown={s.onKeyDown}
        data-testid="scroll"
      >
        <div ref={s.contentRef} data-testid="content" />
      </div>
      {!s.isAtBottom && (
        <button type="button" data-testid="jump" onClick={() => s.scrollToBottom('auto')}>
          Latest
        </button>
      )}
    </div>
  )
}

beforeEach(() => {
  resizeCallback = null
  vi.stubGlobal('ResizeObserver', MockResizeObserver)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    cb(0)
    return 1
  })
  vi.stubGlobal('cancelAnimationFrame', () => {})
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('useStickToBottom', () => {
  it('ignores spurious layout-shrink clamps, unpins on real user scroll-up, and re-pins', () => {
    const metrics = { scrollHeight: 1000, clientHeight: 400, scrollTop: 0 }
    const { rerender } = render(<Harness pinKey="1" />)
    const scrollEl = screen.getByTestId('scroll') as HTMLDivElement
    setMetrics(scrollEl, metrics)

    // Initial bottom snap after layout metrics exist (1000 - 400 = 600)
    rerender(<Harness pinKey="1-init" />)
    expect(metrics.scrollTop).toBe(600)
    expect(screen.queryByTestId('jump')).toBeNull()

    // Spurious browser clamp downward with NO user input -> MUST stay pinned!
    metrics.scrollTop = 562
    metrics.scrollHeight = 1040
    act(() => {
      fireEvent.scroll(scrollEl)
      resizeCallback?.([], {} as ResizeObserver)
    })
    expect(screen.queryByTestId('jump')).toBeNull()
    expect(metrics.scrollTop).toBe(640)

    // Real user wheel-up gesture -> unpins and shows jump button
    act(() => {
      fireEvent.wheel(scrollEl, { deltaY: -120 })
      metrics.scrollTop = 200
      fireEvent.scroll(scrollEl)
    })
    expect(screen.getByTestId('jump')).toBeTruthy()

    // Content grows while unpinned -> stays at user's scroll position
    metrics.scrollHeight = 1600
    act(() => {
      resizeCallback?.([], {} as ResizeObserver)
    })
    expect(metrics.scrollTop).toBe(200)

    // Clicking jump button re-pins and snaps to bottom (1600 - 400 = 1200)
    fireEvent.click(screen.getByTestId('jump'))
    expect(metrics.scrollTop).toBe(1200)
    expect(screen.queryByTestId('jump')).toBeNull()

    // Scroll up via keyboard (PageUp), then simulate new run (pinKey change) -> re-pins
    act(() => {
      fireEvent.keyDown(scrollEl, { key: 'PageUp' })
      metrics.scrollTop = 100
      fireEvent.scroll(scrollEl)
    })
    expect(screen.getByTestId('jump')).toBeTruthy()
    rerender(<Harness pinKey="2" />)
    expect(metrics.scrollTop).toBe(1200)
    expect(screen.queryByTestId('jump')).toBeNull()

    // Scrolling up via scrollbar pointerdown, then back near bottom re-pins automatically
    act(() => {
      fireEvent.pointerDown(scrollEl)
      metrics.scrollTop = 100
      fireEvent.scroll(scrollEl)
    })
    expect(screen.getByTestId('jump')).toBeTruthy()
    act(() => {
      metrics.scrollTop = 1170
      fireEvent.scroll(scrollEl)
    })
    expect(screen.queryByTestId('jump')).toBeNull()
  })

  it('ignores scroll events when hidden (clientHeight === 0)', () => {
    const metrics = { scrollHeight: 1000, clientHeight: 400, scrollTop: 600 }
    render(<Harness pinKey="1" />)
    const scrollEl = screen.getByTestId('scroll') as HTMLDivElement
    setMetrics(scrollEl, metrics)

    metrics.clientHeight = 0
    metrics.scrollTop = 0
    act(() => {
      fireEvent.wheel(scrollEl, { deltaY: -120 })
      fireEvent.scroll(scrollEl)
    })
    expect(screen.queryByTestId('jump')).toBeNull()
  })
})
