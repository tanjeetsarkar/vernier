import { expect, type APIRequestContext, type Page } from '@playwright/test'

import type { BoardEntity, EntityInput } from '../src/api/investigationTypes.ts'

export const clipImage = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAACAAAAAQCAIAAAD4YuoOAAAAIElEQVR4nGN8//UPAy0BE01NH7Vg1IJRC0YtGLWASgAA0EIDALyHLiAAAAAASUVORK5CYII=',
  'base64',
)

export async function seedBoard(request: APIRequestContext, name: string, links: number) {
  const project = await request.post('/v1/projects', { data: { name } })
  expect(project.ok()).toBeTruthy()
  const { id } = await project.json() as { id: string }
  const path = `/v1/projects/${id}`
  const add = async (data: EntityInput) => {
    const result = await request.post(`${path}/entities`, { data })
    expect(result.ok()).toBeTruthy()
    return (await result.json() as BoardEntity).id
  }
  const hub = await add({ schema_type: 'Organization', primary_name: 'Metro Service Cooperative', identifiers: { cik: '123' } })
  const neighborIds: string[] = []
  for (let index = 0; index < links; index++) {
    const entity = await add({
      schema_type: index % 2 ? 'Facility' : 'Document',
      primary_name: `Evidence ${String(index + 1).padStart(2, '0')}`,
    })
    neighborIds.push(entity)
    const response = await request.post(`${path}/links`, { data: {
      source_entity_id: hub, target_entity_id: entity, relation: index % 2 ? 'operates' : 'supports',
      epistemic_status: index % 3 ? 'inferred' : 'co_occurrence',
    } })
    expect(response.ok(), await response.text()).toBeTruthy()
  }
  const block = await request.post('/v1/ingest', { data: {
    plugin: 'web_url', project_id: id, params: { url: 'https://news.example.com/subscriber-bulletin' },
  } })
  expect(block.ok()).toBeTruthy()
  const blockId = (await block.json()).blocked_sources[0].id as string
  const edge = await request.post(`${path}/links`, { data: {
    source_entity_id: hub, target_entity_id: blockId, relation: 'mentions', epistemic_status: 'co_occurrence',
  } })
  expect(edge.ok()).toBeTruthy()
  return { id, path, hub, neighborIds, blockId }
}

export async function openBoard(page: Page, project: string, _mobile: boolean) {
  await page.goto('/')
  await page.getByTestId('project-select').selectOption(project)
  await page.getByTestId('settings-menu-button').click()
  await page.getByTestId('open-board').click()
  await expect(page.getByTestId('investigation-board')).toBeVisible()
}
