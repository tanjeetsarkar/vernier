import { expect, test, type Locator, type Page } from '@playwright/test'

import type { CanvasView } from '../src/api/investigationTypes.ts'
import { clipImage, openBoard, seedBoard } from './investigation_fixtures.ts'

test.use({ actionTimeout: 8_000 })

async function expectNoOverflow(page: Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  expect(overflow).toBe(0)
}

async function dropScreenshot(page: Page, target: Locator) {
  const transfer = await page.evaluateHandle((data) => {
    const item = new DataTransfer()
    item.items.add(new File([new Uint8Array(data)], 'evidence.png', { type: 'image/png' }))
    return item
  }, Array.from(clipImage))
  await target.dispatchEvent('drop', { dataTransfer: transfer })
  await transfer.dispose()
}

test('desktop layouts move unpinned evidence, preserve and persist pins', async ({ page, request }, testInfo) => {
  test.skip(testInfo.project.name !== 'board', 'desktop graphical canvas')
  const fixture = await seedBoard(request, 'Board layout example', 4)
  await openBoard(page, fixture.id, false)
  const node = (id: string) => page.locator(`.react-flow__node[data-id="${id}"]`)
  const position = (id: string) => node(id).evaluate((item: HTMLElement) => item.style.transform)
  const hub = node(fixture.hub)
  const sibling = fixture.neighborIds[0]
  await expect(page.getByTestId('board-flow')).toHaveAttribute('aria-busy', 'false')
  await expect(page.getByTestId('board-layout-error')).toHaveCount(0)
  await expect(hub).toBeVisible()
  await expect(node(sibling)).toBeVisible()
  const pointer = await hub.boundingBox()
  if (!pointer) throw new Error('expected the hub to have a drag target')
  await page.mouse.move(pointer.x + 10, pointer.y + 12)
  await page.mouse.down()
  await page.mouse.move(pointer.x + 88, pointer.y + 67, { steps: 8 })
  await page.mouse.up()
  await expect.poll(async () => {
    const view = await (await request.get(`${fixture.path}/canvas`)).json() as CanvasView
    return view.nodes.find((item) => item.entity_id === fixture.hub)?.pinned
  }).toBe(true)
  const pinnedPosition = await position(fixture.hub)
  const initial = await position(sibling)
  const layout = page.getByTestId('board-layout')
  await layout.selectOption('radial')
  await expect.poll(() => position(sibling)).not.toBe(initial)
  const radial = await position(sibling)
  await layout.selectOption('grouped')
  await expect.poll(() => position(sibling)).not.toBe(radial)
  await expect.poll(() => position(fixture.hub)).toBe(pinnedPosition)
  await expectNoOverflow(page)
  await openBoard(page, fixture.id, false)
  await expect.poll(() => position(fixture.hub)).toBe(pinnedPosition)
  const block = node(fixture.blockId)
  await expect(block.getByTestId('board-blocked-node')).toContainText('Paywall')
  await dropScreenshot(page, block.getByTestId('board-clip-drop'))
  await expect(block.getByTestId('board-blocked-node')).toHaveCount(0)
  await block.getByTestId('board-inspect-node').click()
  await expect(page.getByTestId('manual-clip-result')).toContainText('32 × 16')
})

test('desktop hub opens selective expansion instead of showing all neighbors', async ({ page, request }, testInfo) => {
  test.skip(testInfo.project.name !== 'board', 'desktop graph expansion')
  const fixture = await seedBoard(request, 'Selective expansion example', 17)
  await openBoard(page, fixture.id, false)
  await page.getByTestId('board-expand-neighbors').click()
  const sheet = page.getByRole('dialog', { name: 'Selective Expand' })
  await expect(sheet).toBeVisible()
  await expect(page.locator('.react-flow__node')).not.toHaveCount(19)
})

test('phone explorer runs a transform and resolves a paywall with a dropped image', async ({ page, request }, testInfo) => {
  test.skip(testInfo.project.name !== 'board-mobile', 'phone explorer')
  const fixture = await seedBoard(request, 'Mobile registry investigation', 3)
  await openBoard(page, fixture.id, true)
  await page.getByTestId('settings-menu-button').click()
  const web = page.getByTestId('web-toggle')
  await web.click()
  await expect(web).toBeChecked()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('ego-explorer')).toBeVisible()
  await page.getByLabel('Focal entity').selectOption(fixture.hub)
  await page.getByRole('button', { name: 'Inspect entity' }).click()
  let sheet = page.getByTestId('bottom-sheet')
  await sheet.getByLabel('Choose transform').selectOption('sec_edgar')
  await sheet.getByRole('button', { name: 'Run transform' }).click()
  await expect(sheet.getByTestId('transform-job-status')).toContainText('Transform completed')
  await expect(sheet.getByText(/evidence item/)).toContainText('4 evidence items')
  await expect(sheet.getByRole('listitem').filter({ hasText: /legal name:/ })).toContainText('Metro Service Cooperative')
  await sheet.getByRole('button', { name: 'Close' }).click()
  await page.getByLabel('Focal entity').selectOption(fixture.blockId)
  await page.getByRole('button', { name: 'Inspect entity' }).click()
  sheet = page.getByTestId('bottom-sheet')
  await expect(sheet.getByTestId('manual-clip-card')).toBeVisible()
  await dropScreenshot(page, sheet.getByText('Drop PDF or screenshot'))
  await expect(sheet.getByTestId('manual-clip-card')).toHaveCount(0)
  await expect(sheet.getByTestId('manual-clip-result')).toContainText('32 × 16')
  await expectNoOverflow(page)
  const view = await (await request.get(`${fixture.path}/canvas`)).json() as CanvasView
  expect(view.nodes.find((item) => item.entity_id === fixture.blockId)?.ui_state).toBe('normal')
})
