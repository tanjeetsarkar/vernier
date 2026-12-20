// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import type { Decision, DecisionOutcome } from '../api/types'
import { SheetProvider } from './BottomSheet'
import { DecisionsLog } from './DecisionsLog'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('saves a project check-in without changing untouched details and keeps drafts after errors', async () => {
  const projectId = 'prj_market'
  let decision: Decision = {
    id: 'dec_pricing', run_id: 'run_market', project_id: projectId, title: 'Pricing decision',
    recommendation: 'Run a trial', rationale: 'Estimate churn first.', confidence: 'medium',
    assumptions: [], options: [], evidence_ids: [], created_at: '2026-12-20T10:00:00Z',
    outcome_status: 'pending', review_at: '2027-01-13T09:30:00Z', actual_outcome: 'Trial started',
  }
  const updates: DecisionOutcome[] = []
  const fetch = vi.fn(async (path: string, request: RequestInit) => {
    const scope = `?project_id=${projectId}`
    if (path === `/v1/decisions${scope}`) return Response.json([decision])
    if (path === `/v1/decisions/dec_pricing${scope}`) return Response.json({ decision, evidence: [], views: [] })
    if (path === `/v1/decisions/dec_pricing/outcome${scope}` && request.method === 'POST') {
      const fields = JSON.parse(String(request.body)) as DecisionOutcome
      updates.push(fields)
      if (updates.length === 1) return Response.json({ detail: 'Try again' }, { status: 409 })
      decision = { ...decision, ...fields }
      return Response.json(decision)
    }
    throw new Error(`Unexpected request: ${path}`)
  })
  vi.stubGlobal('fetch', fetch)
  render(<SheetProvider><DecisionsLog projectId={projectId} refreshKey={0} /></SheetProvider>)

  fireEvent.click(await screen.findByRole('button', { name: /Pricing decision/ }))
  const status = await screen.findByRole<HTMLSelectElement>('combobox', { name: 'Outcome status' })
  const review = screen.getByLabelText<HTMLInputElement>('Review date')
  const actual = screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Actual outcome' })
  const lessons = screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Lessons learned' })
  const save = () => fireEvent.click(screen.getByRole('button', { name: 'Save check-in' }))
  expect(review.value).toBe('2027-01-13')
  fireEvent.change(status, { target: { value: 'partial' } })
  fireEvent.change(lessons, { target: { value: 'Separate new and existing customers.' } })
  save()
  expect((await screen.findByRole('alert')).textContent).toContain('Try again')
  expect(lessons.value).toBe('Separate new and existing customers.')
  save()
  await screen.findByText('Check-in saved.')
  expect(updates[1]).toEqual({ outcome_status: 'partial', lessons_learned: 'Separate new and existing customers.' })
  expect(screen.getByText('partial').tagName).toBe('SPAN')

  fireEvent.change(review, { target: { value: '2027-02-02' } })
  fireEvent.change(actual, { target: { value: '' } })
  save()
  await screen.findByText('Check-in saved.')
  expect(updates[2]).toEqual({ outcome_status: 'partial', review_at: '2027-02-02T00:00:00.000Z', actual_outcome: null })
  expect(screen.getByText(/Review: 2027-02-02/)).toBeTruthy()
})
