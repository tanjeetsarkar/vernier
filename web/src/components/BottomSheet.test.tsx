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
})
