import { expect, test } from '@playwright/test'
import { readFile, mkdir } from 'node:fs/promises'

test('SQL, joins, business definitions, quality rules, workflows and benchmark', async ({ page }) => {
  page.setDefaultTimeout(10_000)
  const ids: string[] = []
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto('/#signin')
  await expect(page.getByRole('heading', { name: /^(Analytics overview|Sign in to Stratum Analytics)$/ })).toBeVisible()
  if (await page.getByRole('heading', { name: 'Sign in to Stratum Analytics' }).isVisible()) {
    await page.getByLabel('Username', { exact: true }).fill(process.env.EDA_TEST_USERNAME || 'analyst')
    await page.getByLabel('Password', { exact: true }).fill(process.env.EDA_TEST_PASSWORD || '')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  }
  await expect(page.getByRole('heading', { name: 'Analytics overview' })).toBeVisible()
  async function upload(name: string) {
    const response = await page.request.post('/api/dataset/upload', { multipart: {
      file: { name, mimeType: 'text/csv', buffer: await readFile(`../sample_data/${name}`) },
    } })
    expect(response.status()).toBe(201)
    const dataset = (await response.json()).id as string
    ids.push(dataset)
    return dataset
  }
  const orders = await upload('business_orders.csv')
  const customers = await upload('business_customers.csv')
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(orders)
    await expect(page.getByLabel('Dataset metrics')).toContainText('12')
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    const sql = page.getByRole('region', { name: 'SQL workspace', exact: true })
    await sql.getByLabel('SQL query', { exact: true }).fill('SELECT COUNT(*) AS records, SUM(Revenue) AS revenue FROM dataset_1')
    const query = page.waitForResponse(response => response.url().endsWith('/api/sql/query') && response.request().method() === 'POST')
    await sql.getByRole('button', { name: 'Run query', exact: true }).click()
    const result = await (await query).json()
    expect(result.rows[0]).toEqual({ records: 12, revenue: 1665 })
    await expect(sql.getByRole('cell', { name: '1665', exact: true })).toBeVisible()
    await sql.getByLabel('Analysis name', { exact: true }).fill('Browser reference revenue')
    await sql.getByRole('button', { name: 'Save query', exact: true }).click()
    await expect(sql.getByRole('status')).toContainText('Query saved')

    await page.getByRole('link', { name: 'Join datasets', exact: true }).click()
    const join = page.getByRole('region', { name: 'Join datasets', exact: true })
    await join.getByLabel('Left dataset', { exact: true }).selectOption(orders)
    await join.getByLabel('Right dataset', { exact: true }).selectOption(customers)
    await join.getByLabel('Left key', { exact: true }).selectOption('CustomerID')
    await join.getByLabel('Right key', { exact: true }).selectOption('CustomerID')
    await join.getByRole('button', { name: 'Preview join', exact: true }).click()
    await expect(join.getByText('many_to_many', { exact: true })).toBeVisible()
    await join.getByRole('checkbox', { name: 'I reviewed any many-to-many row multiplication' }).check()
    const joined = page.waitForResponse(response => response.url().endsWith('/api/business/join') && response.request().method() === 'POST')
    await join.getByRole('button', { name: 'Confirm and create joined dataset' }).click()
    const joinedResponse = await joined
    expect(joinedResponse.status()).toBe(200)
    const joinedDataset = (await joinedResponse.json()).dataset.id
    ids.push(joinedDataset)
    await expect(page.getByLabel('Active dataset')).toHaveValue(joinedDataset)
    await page.getByLabel('Active dataset').selectOption(orders)
    await page.getByRole('link', { name: 'Business reports', exact: true }).click()

    const business = page.getByRole('region', { name: 'Business reporting', exact: true })
    await business.getByLabel('Date', { exact: true }).selectOption('OrderDate')
    await business.getByLabel('Value', { exact: true }).selectOption('Revenue')
    await business.getByLabel('Customer / entity', { exact: true }).selectOption('CustomerID')
    await business.getByLabel('Segment', { exact: true }).selectOption('Category')
    await business.getByLabel('Status', { exact: true }).selectOption('Status')
    await business.getByLabel('Included statuses', { exact: true }).fill('paid')
    await business.getByLabel('Period start', { exact: true }).fill('2026-02-01')
    await business.getByLabel('Period end (exclusive)', { exact: true }).fill('2026-03-01')
    const compared = page.waitForResponse(response => response.url().endsWith('/api/business/metrics'))
    await business.getByRole('button', { name: 'Calculate comparison' }).click()
    expect((await (await compared).json()).current.value).toBe(340)
    const reportName = `Browser monthly report ${orders.slice(0, 8)}`
    await business.getByLabel('Report name', { exact: true }).fill(reportName)
    await business.getByRole('button', { name: 'Save reusable report' }).click()
    await expect(business.getByRole('status')).toContainText('Report workflow saved')
    await business.getByText('Saved workflows', { exact: true }).click()
    const report = business.locator('.workflow-list > div').filter({ hasText: reportName })
    const submitted = page.waitForResponse(response => response.url().endsWith('/api/jobs') && response.request().method() === 'POST')
    await report.getByRole('button', { name: 'Run in background' }).click()
    const job = await (await submitted).json()
    await expect.poll(async () => (await (await page.request.get(`/api/jobs/${job.id}`)).json()).status).toBe('succeeded')
    await page.getByRole('link', { name: 'Jobs & activity', exact: true }).click()
    await expect(page.getByText('workflow · succeeded', { exact: true }).first()).toBeVisible({ timeout: 20000 })
    await page.getByRole('button', { name: 'Run correctness benchmark', exact: true }).click()
    await expect(page.getByText('business-fixture-v1', { exact: true })).toBeVisible({ timeout: 20000 })
    await page.getByRole('link', { name: 'Business reports', exact: true }).click()
    await business.getByText('Data-quality rules', { exact: true }).click()
    await business.getByLabel('Column', { exact: true }).selectOption('Revenue')
    const quality = page.waitForResponse(response => response.url().endsWith('/api/business/quality'))
    await business.getByRole('button', { name: 'Check records' }).click()
    expect((await (await quality).json()).rules[0].failure_count).toBe(1)
    await business.getByText('Record 1 details', { exact: true }).first().click()
    const samples = business.locator('summary').filter({ hasText: /^Samples$/ })
    await expect(samples).toBeVisible()
    await expect(business.getByRole('cell', { name: 'o011', exact: true })).toBeVisible()
    await mkdir('../.run/screenshots', { recursive: true })
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({ path: '../.run/screenshots/business-workspace.png', fullPage: true })
    await page.setViewportSize({ width: 390, height: 844 })
    await page.screenshot({ path: '../.run/screenshots/business-mobile.png', fullPage: true })
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    expect(errors).toEqual([])
  } finally {
    for (const id of ids) await page.request.delete(`/api/dataset/${id}`)
  }
})
