import { expect, test } from '@playwright/test'
import { mkdir } from 'node:fs/promises'

test('uploads once, restores the dataset, analyzes, cleans, exports and deletes it', async ({ page, request }) => {
  const failures: string[] = []
  page.on('pageerror', error => failures.push(error.message))
  page.on('console', message => {
    if (message.type() === 'error') failures.push(`${message.location().url}: ${message.text()}`)
  })
  page.on('response', response => {
    if (response.status() >= 400) failures.push(`${response.status()} ${response.url()}`)
  })
  await page.goto('/#signin')
  await expect(page.getByRole('heading', { name: /^(Analytics overview|Sign in to Stratum Analytics)$/ })).toBeVisible()
  if (await page.getByRole('heading', { name: 'Sign in to Stratum Analytics' }).isVisible()) {
    await page.getByLabel('Username', { exact: true }).fill(process.env.EDA_TEST_USERNAME || 'analyst')
    await page.getByLabel('Password', { exact: true }).fill(process.env.EDA_TEST_PASSWORD || '')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  }
  await expect(page.getByRole('heading', { name: 'Analytics overview' })).toBeVisible()
  if (await page.getByRole('button', { name: 'Choose CSV', exact: true }).isVisible()) {
    await expect(page.locator('.upload-hero')).toHaveCSS('opacity', '1')
    await mkdir('../.run/screenshots', { recursive: true })
    await page.screenshot({ path: '../.run/screenshots/welcome.png', fullPage: true })
  }
  const uploaded = page.waitForResponse(response => response.url().endsWith('/api/dataset/upload') && response.request().method() === 'POST')
  await page.locator('input[type=file]').setInputFiles('../sample_data/sales_dataset.csv')
  const uploadResponse = await uploaded
  expect(uploadResponse.status()).toBe(201)
  const id = (await uploadResponse.json()).id as string
  await expect(page.getByRole('heading', { name: 'Dataset overview' })).toBeVisible()
  const picker = page.getByLabel('Active dataset')
  await expect(picker).toHaveValue(id)
  try {
    await expect(page.getByLabel('Dataset metrics')).toContainText('1,212')
    await expect(page.getByLabel('Dataset metrics')).toContainText('78 missing cells')
    await expect(page.getByLabel('Dataset metrics')).toContainText('12 duplicate rows')
    await page.reload()
    await expect(picker).toHaveValue(id)
    await page.getByRole('link', { name: 'Data preview', exact: true }).click()
    const search = page.getByRole('textbox', { name: 'Search dataset' })
    await search.fill('Desk lamp')
    await expect(page.getByRole('cell', { name: 'Desk lamp', exact: true }).first()).toBeVisible()
    await expect(page.getByRole('cell', { name: 'Trail backpack', exact: true })).toHaveCount(0)

    await page.getByRole('link', { name: 'Analyst & canvas', exact: true }).click()
    await page.getByRole('textbox', { name: 'Ask the analyst' }).fill('Generate a monthly revenue trend, a category-wise sales comparison, and a correlation heatmap.')
    await page.getByRole('button', { name: 'Send question' }).click()
    await expect(page.getByRole('heading', { name: 'What I found' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Expand widget' })).toHaveCount(6)
    await page.getByRole('button', { name: 'Expand widget' }).first().click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    const firstChart = page.getByRole('link', { name: 'Download chart PNG' }).first()
    const png = page.waitForEvent('download')
    await firstChart.click()
    expect((await png).suggestedFilename()).toMatch(/\.png$/)

    const resize = page.locator('.react-resizable-handle').first()
    await resize.scrollIntoViewIfNeeded()
    const grip = await resize.boundingBox()
    if (!grip) throw new Error('The first widget has no resize handle.')
    const initialHeight = await page.locator('.react-grid-item').first().evaluate(element => element.getBoundingClientRect().height)
    await page.mouse.move(grip.x + grip.width / 2, grip.y + grip.height / 2)
    await page.mouse.down()
    await page.mouse.move(grip.x + grip.width / 2, grip.y + grip.height / 2 - 85, { steps: 8 })
    await page.mouse.up()
    await expect.poll(() => page.locator('.react-grid-item').first().evaluate(element => element.getBoundingClientRect().height)).toBeLessThan(initialHeight)
    const firstHandle = page.locator('.widget-handle').first()
    const secondHandle = page.locator('.widget-handle').nth(1)
    await firstHandle.scrollIntoViewIfNeeded()
    const firstY = async () => (await firstHandle.boundingBox())?.y ?? 0
    const secondY = async () => (await secondHandle.boundingBox())?.y ?? 0
    await expect.poll(async () => (await firstY()) < (await secondY())).toBe(true)
    const handle = await firstHandle.boundingBox()
    const target = await secondHandle.boundingBox()
    if (!handle || !target) throw new Error('The widgets have no drag handles.')
    await page.mouse.move(handle.x + 25, handle.y + 15)
    await page.mouse.down()
    await page.mouse.move(target.x + 25, target.y + 100, { steps: 14 })
    await page.mouse.up()
    await expect.poll(async () => (await firstY()) > (await secondY())).toBe(true)
    await page.getByRole('button', { name: 'Remove widget' }).first().click()
    await expect(page.getByRole('button', { name: 'Expand widget' })).toHaveCount(5)
    await page.getByRole('button', { name: 'Add results to canvas' }).click()
    await expect(page.getByRole('button', { name: 'Expand widget' })).toHaveCount(6)
    await page.reload()
    await expect(page.getByRole('button', { name: 'Expand widget' })).toHaveCount(6)
    await page.getByRole('link', { name: 'Overview', exact: true }).click()
    await expect(page.getByRole('img', { name: 'Missing values by column' }).locator('.recharts-bar-rectangle').first()).toBeVisible()

    await mkdir('../.run/screenshots', { recursive: true })
    await page.screenshot({ path: '../.run/screenshots/workspace.png', fullPage: true })
    await page.setViewportSize({ width: 390, height: 844 })
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    await page.screenshot({ path: '../.run/screenshots/workspace-mobile.png', fullPage: true })

    await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
    await page.getByRole('link', { name: 'Clean data', exact: true }).click()
    await page.getByRole('button', { name: 'Review change' }).click()
    await expect(page.getByRole('dialog', { name: 'Apply this cleaning change?' })).toBeVisible()
    await page.getByRole('button', { name: 'Apply change' }).click()
    await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
    await page.getByRole('link', { name: 'Overview', exact: true }).click()
    await expect(page.getByLabel('Dataset metrics')).toContainText('1,200')
    await expect(page.getByRole('button', { name: 'Expand widget' })).toHaveCount(0)
    await page.reload()
    await expect(page.getByLabel('Dataset metrics')).toContainText('1,200')
    await expect(page.getByRole('button', { name: 'Expand widget' })).toHaveCount(0)
    await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
    await page.getByRole('link', { name: 'Clean data', exact: true }).click()
    await page.getByRole('button', { name: 'Undo last change' }).click()
    await page.getByRole('button', { name: 'Confirm undo' }).click()
    await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
    await page.getByRole('link', { name: 'Overview', exact: true }).click()
    await expect(page.getByLabel('Dataset metrics')).toContainText('1,212')

    for (const format of ['CSV', 'Excel']) {
      const download = page.waitForEvent('download')
      await page.getByRole('link', { name: format, exact: true }).or(page.getByRole('button', { name: format, exact: true })).click()
      expect((await download).suggestedFilename()).toContain('cleaned-data.')
    }
    const pdf = page.waitForEvent('download')
    await page.getByRole('button', { name: 'PDF report' }).click()
    expect((await pdf).suggestedFilename()).toBe('eda-report.pdf')

    await page.getByRole('button', { name: 'Delete dataset' }).click()
    await page.getByRole('dialog', { name: 'Delete this dataset?' }).getByRole('button', { name: 'Delete dataset' }).click()
    await expect(page.locator(`option[value="${id}"]`)).toHaveCount(0)
    expect(failures).toEqual([])
  } finally {
    const datasets = await request.get('/api/dataset')
    if (datasets.ok() && (await datasets.json()).some((item: { id: string }) => item.id === id)) {
      await request.delete(`/api/dataset/${id}`)
    }
  }
})
