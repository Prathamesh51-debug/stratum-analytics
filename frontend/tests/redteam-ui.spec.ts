import { expect, test } from '@playwright/test'

async function enter(page: import('@playwright/test').Page) {
  await page.goto('/#signin')
  await expect(page.getByRole('heading', { name: /^(Analytics overview|Sign in to Stratum Analytics)$/ })).toBeVisible()
  if (await page.getByRole('heading', { name: 'Sign in to Stratum Analytics' }).isVisible()) {
    await page.getByLabel('Username', { exact: true }).fill(process.env.EDA_TEST_USERNAME || 'analyst')
    await page.getByLabel('Password', { exact: true }).fill(process.env.EDA_TEST_PASSWORD || '')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  }
  await expect(page.getByRole('button', { name: 'Accounts and access', exact: true })).toBeVisible()
}

test('report builder retains cohort and quality definitions, history, and lifecycle', async ({ page }) => {
  await enter(page)
  const uploaded = await page.request.post('/api/dataset/upload', { multipart: { file: { name: 'report-builder-test.csv', mimeType: 'text/csv', buffer: Buffer.from('Date,Customer,Amount\n2026-01-01,A,10\n2026-01-02,B,20\n2026-02-01,A,30\n') } } })
  expect(uploaded.status()).toBe(201)
  const id = (await uploaded.json()).id as string
  let workflowId = ''
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('link', { name: 'Business reports', exact: true }).click()
    const business = page.getByRole('region', { name: 'Business reporting', exact: true })
    await business.getByLabel('Date', { exact: true }).selectOption('Date')
    await business.getByLabel('Value', { exact: true }).selectOption('Amount')
    await business.getByLabel('Customer / entity', { exact: true }).selectOption('Customer')
    await business.getByLabel('Period start', { exact: true }).fill('2026-01-01')
    await business.getByLabel('Period end (exclusive)', { exact: true }).fill('2026-03-01')
    await business.getByRole('checkbox', { name: 'Cohort retention', exact: true }).check()
    await business.getByText('Data-quality rules', { exact: true }).click()
    await business.getByLabel('Rule', { exact: true }).selectOption('range')
    await business.getByLabel('Column', { exact: true }).selectOption('Amount')
    await business.getByRole('button', { name: 'Check records', exact: true }).click()
    await expect(business.getByRole('alert')).toContainText('at least one range bound')
    await business.getByLabel('Minimum (optional)', { exact: true }).fill('0')
    const checked = page.waitForResponse(response => response.url().endsWith('/api/business/quality'))
    await business.getByRole('button', { name: 'Check records', exact: true }).click()
    const quality = await checked
    expect(quality.request().postDataJSON().rules[0]).toEqual({ kind: 'range', column: 'Amount', min: 0 })
    expect((await quality.json()).rules[0].failure_count).toBe(0)
    await business.getByRole('button', { name: 'Add rule to report', exact: true }).click()
    const reportName = `Validated report ${id.slice(0, 8)}`
    await business.getByLabel('Report name', { exact: true }).fill(reportName)
    const saving = page.waitForResponse(response => response.url().endsWith('/api/business/workflows') && response.request().method() === 'POST')
    await business.getByRole('button', { name: 'Save reusable report', exact: true }).click()
    const saved = await (await saving).json()
    workflowId = saved.id
    expect(saved.config.cohorts.entity_column).toBe('Customer')
    expect(saved.config.quality.rules).toEqual([{ kind: 'range', column: 'Amount', min: 0, max: null, allowed_values: [], reference_dataset_id: null, reference_column: null }])
    await business.getByText('Saved workflows', { exact: true }).click()
    const report = business.locator('.workflow-list > div').filter({ hasText: reportName })
    const running = page.waitForResponse(response => response.url().endsWith(`/api/business/workflows/${workflowId}/run`))
    await report.getByRole('button', { name: 'Run on active dataset', exact: true }).click()
    const run = await (await running).json()
    expect(run.result.metrics.current.value).toBe(60)
    expect(run.result.cohorts.cohorts[0].retention[1].retention_percent).toBe(50)
    expect(run.result.quality.passed).toBe(true)
    await business.getByRole('button', { name: 'View report run history' }).click()
    await expect(business.getByRole('region', { name: 'Report run history' })).toContainText(reportName)
    await report.getByText('Manage report', { exact: true }).click()
    await report.getByLabel(`Rename ${reportName}`, { exact: true }).fill(`Renamed ${reportName}`)
    await report.getByRole('button', { name: 'Rename report', exact: true }).click()
    await expect(business.getByRole('status')).toContainText('Report renamed')
    await report.getByRole('button', { name: 'Delete saved report', exact: true }).click()
    await page.getByRole('dialog', { name: 'Delete saved report?' }).getByRole('button', { name: 'Cancel', exact: true }).click()
    await expect(report).toBeVisible()
    await report.getByRole('button', { name: 'Delete saved report', exact: true }).click()
    await page.getByRole('button', { name: 'Confirm delete report', exact: true }).click()
    await expect(business.getByRole('status')).toContainText('Saved report deleted')
    workflowId = ''
    expect((await (await page.request.get(`/api/business/runs?dataset_id=${id}`)).json()).some((entry: { id: string }) => entry.id === run.id)).toBe(true)
  } finally {
    if (workflowId) await page.request.delete(`/api/business/workflows/${workflowId}`)
    await page.request.delete(`/api/dataset/${id}`)
  }
})

test('SQL exposes truncation and failures, clears stale results, and manages saved queries', async ({ page }) => {
  page.setDefaultTimeout(10000)
  await enter(page)
  const uploaded = await page.request.post('/api/dataset/upload', { multipart: { file: { name: 'sql-boundary-ui.csv', mimeType: 'text/csv', buffer: Buffer.from('Value\n1\n2\n') } } })
  expect(uploaded.status()).toBe(201)
  const id = (await uploaded.json()).id as string
  let queryId = ''
  let materializedId = ''
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    const sql = page.getByRole('region', { name: 'SQL workspace', exact: true })
    await sql.getByLabel('SQL query', { exact: true }).fill('WITH RECURSIVE nums(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM nums WHERE n<1005) SELECT n FROM nums')
    await sql.getByRole('button', { name: 'Run query', exact: true }).click()
    await expect(sql.getByRole('status')).toContainText('Only the first 1,000 rows')
    await sql.getByRole('checkbox', { name: 'Open result as a new dataset' }).check()
    const materializing = page.waitForResponse(response => response.url().endsWith('/api/sql/query') && response.request().method() === 'POST')
    await sql.getByRole('button', { name: 'Run query', exact: true }).click()
    materializedId = (await (await materializing).json()).dataset.id
    await expect(page.getByRole('heading', { level: 1, name: 'Analytics overview' })).toBeVisible()
    await expect(page.getByRole('status').filter({ hasText: 'truncated SQL result' })).toBeVisible()
    await page.reload()
    await expect(page.getByRole('status').filter({ hasText: 'truncated SQL result' })).toBeVisible()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    await sql.getByLabel('SQL query', { exact: true }).fill('DELETE FROM dataset_1')
    await expect(sql.locator('td')).toHaveCount(0)
    await sql.getByRole('button', { name: 'Run query', exact: true }).click()
    await expect(sql.getByRole('alert')).toContainText('SELECT')
    await sql.getByLabel('SQL query', { exact: true }).fill('SELECT COUNT(*) AS records FROM dataset_1')
    await sql.getByLabel('Analysis name', { exact: true }).fill('UI managed query')
    const saving = page.waitForResponse(response => response.url().endsWith('/api/sql/saved') && response.request().method() === 'POST')
    await sql.getByRole('button', { name: 'Save query', exact: true }).click()
    queryId = (await (await saving).json()).id
    await sql.getByLabel('Load saved query').selectOption(queryId)
    await sql.getByRole('button', { name: 'Delete saved query', exact: true }).click()
    await expect(sql.getByRole('status')).toContainText('Saved query deleted')
    queryId = ''
    await page.route(`**/api/dataset/${id}/info`, route => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Column metadata is temporarily unavailable. Retry after reopening this dataset.' }) }))
    await page.reload()
    await page.getByRole('link', { name: 'Business reports', exact: true }).click()
    await expect(page.getByRole('region', { name: 'Business reporting', exact: true }).getByRole('alert')).toContainText('Column metadata is temporarily unavailable')
    await page.unroute(`**/api/dataset/${id}/info`)
    await page.getByRole('button', { name: 'Retry report columns', exact: true }).click()
    await expect(page.getByRole('region', { name: 'Business reporting', exact: true }).getByRole('alert')).toHaveCount(0)
    await expect(page.getByRole('region', { name: 'Business reporting', exact: true }).getByLabel('Date', { exact: true }).locator('option[value="Value"]')).toHaveCount(1)
  } finally {
    if (queryId) await page.request.delete(`/api/sql/saved/${queryId}`)
    if (materializedId) await page.request.delete(`/api/dataset/${materializedId}`)
    await page.request.delete(`/api/dataset/${id}`, { timeout: 10000 })
  }
})
