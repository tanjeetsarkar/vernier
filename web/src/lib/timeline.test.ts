import { describe, expect, it } from 'vitest'

import type { RunEvent } from '../api/types'
import { parseSseChunk } from '../api/client'
import fixture from './__fixtures__/northeast_events.json'
import { activeStep, emptyRun, liveStatusLabel, reduceEvent, reduceEvents } from './timeline'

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

  it('tracks data_organized and view_created events and computes liveStatusLabel', () => {
    const base = emptyRun()
    const afterOrg = reduceEvent(base, {
      seq: 1,
      run_id: 'run_1',
      event_type: 'data_organized',
      created_at: '2026-12-24T00:00:00Z',
      payload: {
        coverage: 'MISSING',
        source_count: 3,
        doc_ids: ['doc_1', 'doc_2', 'doc_3'],
        sources: [{ doc_id: 'doc_1', title: 'Pricing', domain: 'example.com' }],
        blocked_count: 0,
        extracted_table: { dataset_id: 'ds_web', table_name: 'web_extracted_run_1', row_count: 6 },
      },
    })
    expect(afterOrg.organized?.sourceCount).toBe(3)
    expect(afterOrg.organized?.extractedTable?.table_name).toBe('web_extracted_run_1')
    expect(liveStatusLabel(afterOrg)).toBe('Structured 3 source(s)')

    const afterView = reduceEvent(afterOrg, {
      seq: 2,
      run_id: 'run_1',
      event_type: 'view_created',
      created_at: '2026-12-24T00:00:01Z',
      payload: { view_id: 'viz_1', kind: 'chart', title: 'GPU pricing', synthesized: true },
    })
    expect(afterView.createdViews).toEqual([
      { viewId: 'viz_1', kind: 'chart', title: 'GPU pricing', synthesized: true },
    ])
  })

  it('tracks v1.1 research plan, facet progress, ontology updates, and report patches', () => {
    const planned = reduceEvent(emptyRun(), {
      seq: 1,
      run_id: 'run_v11',
      event_type: 'research_plan_ready',
      created_at: '2026-12-25T10:00:00Z',
      payload: {
        pack_id: 'software_tech',
        subject: 'Supabase',
        facets: [
          { facet_id: 'overview', label: 'Overview', search_query: 'Supabase overview', status: 'pending' },
          { facet_id: 'competitors', label: 'Competitors', search_query: 'Supabase alternatives', status: 'pending' },
        ],
      },
    })
    expect(planned.researchPlan?.packId).toBe('software_tech')
    expect(planned.researchPlan?.facets[0].status).toBe('pending')

    const faceted = reduceEvent(planned, {
      seq: 2,
      run_id: 'run_v11',
      event_type: 'facet_completed',
      created_at: '2026-12-25T10:00:01Z',
      payload: { facet_id: 'overview', sources_added: 2, status: 'completed' },
    })
    expect(faceted.researchPlan?.facets[0].status).toBe('completed')
    expect(faceted.researchPlan?.facets[1].status).toBe('pending')

    const onto = reduceEvent(faceted, {
      seq: 3,
      run_id: 'run_v11',
      event_type: 'ontology_updated',
      created_at: '2026-12-25T10:00:02Z',
      payload: { nodes_added: 5, edges_added: 4, total_nodes: 12 },
    })
    expect(onto.ontologyUpdate).toEqual({ nodesAdded: 5, edgesAdded: 4, totalNodes: 12 })

    const patched = reduceEvent(onto, {
      seq: 4,
      run_id: 'run_v11',
      event_type: 'report_patched',
      created_at: '2026-12-25T10:00:03Z',
      payload: { version: 2, changed_block_ids: ['exec_summary', 'followup_v2'] },
    })
    expect(patched.lastReportPatch).toEqual({
      version: 2,
      changedBlockIds: ['exec_summary', 'followup_v2'],
    })
  })

  it('closes orphaned running steps on terminal events so status never stays stuck', () => {
    const running = reduceEvent(emptyRun(), {
      seq: 1,
      run_id: 'run_stuck',
      event_type: 'step_started',
      created_at: '2026-12-28T00:00:00Z',
      payload: {
        step_id: 'stp_synth',
        kind: 'synthesis',
        label: 'Verifying evidence and finalizing answer',
      },
    })
    expect(liveStatusLabel(running)).toBe('Verifying evidence and finalizing answer')

    const completed = reduceEvent(running, {
      seq: 2,
      run_id: 'run_stuck',
      event_type: 'run_completed',
      created_at: '2026-12-28T00:00:05Z',
      payload: { final_answer: 'Done.', citations: [], unverified_ids: [] },
    })
    expect(activeStep(completed)).toBeNull()
    expect(liveStatusLabel(completed)).toBe('Complete')
    const synthStep = completed.items.find((i) => i.type === 'step' && i.id === 'stp_synth')
    expect(synthStep?.type === 'step' && synthStep.status).toBe('ok')

    const failed = reduceEvent(running, {
      seq: 2,
      run_id: 'run_stuck',
      event_type: 'run_failed',
      created_at: '2026-12-28T00:00:05Z',
      payload: { error: 'budget_exceeded: per-run max_tokens reached' },
    })
    expect(activeStep(failed)).toBeNull()
    expect(liveStatusLabel(failed)).toBe('Run failed')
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
