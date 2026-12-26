// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { useSheet } from '../lib/sheet'
import { SheetProvider } from './BottomSheet'

function Openers() {
  const sheet = useSheet()
  return (
    <>
      <button onClick={() => sheet.open('First', <p>first body</p>)}>open first</button>
      <button onClick={() => sheet.open('Second', <p>second body</p>)}>open second</button>
    </>
  )
}

const renderSheet = () =>
  render(
    <SheetProvider>
      <Openers />
    </SheetProvider>,
  )

afterEach(cleanup)

describe('BottomSheet', () => {
  it('never stacks: opening a second sheet replaces the first', () => {
    renderSheet()
    fireEvent.click(screen.getByText('open first'))
    fireEvent.click(screen.getByText('open second'))
    expect(screen.getAllByTestId('bottom-sheet')).toHaveLength(1)
    expect(screen.getByRole('dialog', { name: 'Second' })).toBeTruthy()
    expect(screen.queryByText('first body')).toBeNull()
  })

  it('closes with the X button and with browser Back', () => {
    renderSheet()
    fireEvent.click(screen.getByText('open first'))
    fireEvent.click(screen.getByTestId('sheet-close'))
    expect(screen.queryByTestId('bottom-sheet')).toBeNull()

    fireEvent.click(screen.getByText('open second'))
    act(() => {
      window.dispatchEvent(new PopStateEvent('popstate'))
    })
    expect(screen.queryByTestId('bottom-sheet')).toBeNull()
  })

  it('pushes exactly one history entry per open sheet', () => {
    renderSheet()
    const before = window.history.length
    fireEvent.click(screen.getByText('open first'))
    fireEvent.click(screen.getByText('open second'))
    expect(window.history.length).toBe(before + 1)
  })

  it('supports 18%, 55%, and 92% snap points via handle tap and touch drag', () => {
    renderSheet()
    fireEvent.click(screen.getByText('open first'))
    const sheet = screen.getByTestId('bottom-sheet')
    const handle = screen.getByTestId('sheet-handle')

    expect(sheet.getAttribute('data-snap-point')).toBe('55')
    fireEvent.click(handle)
    expect(sheet.getAttribute('data-snap-point')).toBe('92')
    fireEvent.click(handle)
    expect(sheet.getAttribute('data-snap-point')).toBe('18')
    fireEvent.click(handle)
    expect(sheet.getAttribute('data-snap-point')).toBe('55')

    // Drag upward from 55% -> snaps to 92%.
    const originalHeight = window.innerHeight
    Object.defineProperty(window, 'innerHeight', { value: 800, configurable: true })
    fireEvent.touchStart(handle, { touches: [{ clientY: 400 }] })
    fireEvent.touchMove(handle, { touches: [{ clientY: 100 }] })
    fireEvent.touchEnd(handle)
    expect(sheet.getAttribute('data-snap-point')).toBe('92')

    // Drag far downward -> closes the sheet.
    fireEvent.touchStart(handle, { touches: [{ clientY: 100 }] })
    fireEvent.touchMove(handle, { touches: [{ clientY: 780 }] })
    fireEvent.touchEnd(handle)
    expect(screen.queryByTestId('bottom-sheet')).toBeNull()
    Object.defineProperty(window, 'innerHeight', { value: originalHeight, configurable: true })
  })
})
