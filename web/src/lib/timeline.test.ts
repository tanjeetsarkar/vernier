import { describe, expect, it } from 'vitest'

import type { RunEvent } from '../api/types'
import { parseSseChunk } from '../api/client'
import fixture from './__fixtures__/northeast_events.json'
import { activeStep, emptyRun, reduceEvent, reduceEvents } from './timeline'

// Real event log captured from the backend (kept in sync by tests/integration/test_web_contract.py).
const events = fixture as RunEvent[]
const pauseAt = events.findIndex((e) => e.event_type === 'approval_required')

describe('timeline reducer', () => {
  it('shows where the app decided to look, and why', () => {
    const state = reduceEvents(events)
    const routing = state.items.find((i) => i.type === 'step' && i.kind === 'routing')
    expect(routing?.type === 'step' && routing.plan?.intents).toContain('quantitative')
    const selected =
      routing?.type === 'step' ? routing.plan?.candidates.filter((c) => c.selected) : []
    expect(selected?.map((c) => c.kind)).toEqual(expect.arrayContaining(['dataset', 'documents']))
    expect(selected?.every((c) => c.reason.length > 0)).toBe(true)
  })

  it('tracks the step in progress while the run is live', () => {
    const started = events.findIndex((e) => e.event_type === 'tool_call')
    const live = reduceEvents(events.slice(0, started + 1))
    expect(live.status).toBe('running')
    expect(activeStep(live)?.tool).toBe('list_sources')
    expect(activeStep(reduceEvents(events))).toBeNull()
  })

  it('pauses on an approval and resumes after it is resolved', () => {
    const paused = reduceEvents(events.slice(0, pauseAt + 1))
    expect(paused.status).toBe('awaiting_approval')
    expect(paused.pendingApprovalId).toMatch(/^apr_/)
    const done = reduceEvents(events)
    expect(done.pendingApprovalId).toBeNull()
    const approval = done.items.find((i) => i.type === 'approval')
    expect(approval?.type === 'approval' && approval.resolution).toBe('approved')
  })

  it('collects views, decisions, and the cited answer', () => {
    const done = reduceEvents(events)
    expect(done.status).toBe('completed')
    expect(done.views.map((v) => v.kind)).toEqual(['chart'])
    expect(done.decisions[0].evidenceIds.length).toBeGreaterThan(0)
    expect(new Set(done.citations.map((c) => c.kind))).toEqual(new Set(['dataset', 'document']))
    expect(done.unverifiedIds).toEqual([])
    expect(done.provenance?.sql_queries.length).toBe(1)
    expect(done.provenance?.passages.map((p) => p.source_id)).toEqual(done.citations.map((c) => c.id))
  })

  it('ignores replayed events so reconnects are idempotent', () => {
    const once = reduceEvents(events)
    const twice = reduceEvents(events, once)
    expect(twice).toBe(once)
    expect(reduceEvent(once, events[0])).toBe(once)
    expect(reduceEvents(events, emptyRun()).items.length).toBe(once.items.length)
  })
})

describe('SSE parsing', () => {
  it('keeps partial frames for the next chunk', () => {
    const frame = (e: RunEvent) => `id: ${e.seq}\nevent: ${e.event_type}\ndata: ${JSON.stringify(e)}\n\n`
    const text = frame(events[0]) + frame(events[1]).slice(0, 20)
    const first = parseSseChunk(text)
    expect(first.events.map((e) => e.seq)).toEqual([1])
    const second = parseSseChunk(first.rest + frame(events[1]).slice(20) + ': ping\n\n')
    expect(second.events.map((e) => e.seq)).toEqual([2])
    expect(second.rest).toBe('')
  })
})
