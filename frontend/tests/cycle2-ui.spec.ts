import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

async function enter(page: Page) {
  page.setDefaultTimeout(10000)
  await page.goto('/#signin')
  await expect(page.getByRole('heading', { name: /^(Analytics overview|Sign in to Stratum Analytics)$/ })).toBeVisible()
  if (await page.getByRole('heading', { name: 'Sign in to Stratum Analytics' }).isVisible()) {
    await page.getByLabel('Username', { exact: true }).fill(process.env.EDA_TEST_USERNAME || 'analyst')
    await page.getByLabel('Password', { exact: true }).fill(process.env.EDA_TEST_PASSWORD || '')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  }
  await expect(page.getByRole('button', { name: 'Accounts and access', exact: true })).toBeVisible()
}
async function upload(page: Page, name: string, body: string) {
  const response = await page.request.post('/api/dataset/upload', { multipart: { file: { name, mimeType: 'text/csv', buffer: Buffer.from(body) } } })
  expect(response.status()).toBe(201)
  return (await response.json()).id as string
}

test('SQL draft survives active dataset switches without changing selected table order', async ({ page }) => {
  await enter(page)
  const first = await upload(page, 'cycle2-first.csv', 'Value\n10\n')
  const second = await upload(page, 'cycle2-second.csv', 'Value\n20\n')
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(first)
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    await page.getByLabel('SQL query', { exact: true }).fill('SELECT Value AS remembered FROM dataset_1')
    await page.getByLabel('Analysis name', { exact: true }).fill('Keep this draft')
    await page.getByLabel('Active dataset').selectOption(second)
    await expect(page.getByLabel('SQL query', { exact: true })).toHaveValue('SELECT Value AS remembered FROM dataset_1')
    await expect(page.getByLabel('Analysis name', { exact: true })).toHaveValue('Keep this draft')
    const selected = page.locator('.dataset-checklist label').filter({ hasText: 'cycle2-first.csv' })
    await expect(selected.locator('input')).toBeChecked()
  } finally { await page.request.delete(`/api/dataset/${first}`); await page.request.delete(`/api/dataset/${second}`) }
})

test('saved SQL aliases retain missing ordinal slots until explicitly replaced', async ({ page }) => {
  await enter(page)
  const first = await upload(page, 'cycle2-missing.csv', 'Value\n10\n')
  const second = await upload(page, 'cycle2-survivor.csv', 'Value\n20\n')
  const replacement = await upload(page, 'cycle2-replacement.csv', 'Value\n30\n')
  const response = await page.request.post('/api/sql/saved', { data: { name: 'Ordered source regression', query: 'SELECT a.Value AS left_value, b.Value AS right_value FROM dataset_1 a CROSS JOIN dataset_2 b', source: 'uploads', dataset_ids: [first, second] } })
  expect(response.status()).toBe(201)
  const savedId = (await response.json()).id
  try {
    await page.request.delete(`/api/dataset/${first}`)
    await page.reload()
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    await page.getByLabel('Load saved query').selectOption(savedId)
    await expect(page.getByRole('button', { name: 'Run query', exact: true })).toBeDisabled()
    await page.getByLabel('Replace source for dataset_1', { exact: true }).selectOption(replacement)
    await page.getByRole('button', { name: 'Apply source replacements', exact: true }).click()
    const executed = page.waitForResponse(result => result.url().endsWith('/api/sql/query') && result.request().method() === 'POST')
    await page.getByRole('button', { name: 'Run query', exact: true }).click()
    const result = await (await executed).json()
    expect(result.rows).toEqual([{ left_value: 30, right_value: 20 }])
  } finally {
    await page.request.delete(`/api/sql/saved/${savedId}`)
    for (const id of [second, replacement]) await page.request.delete(`/api/dataset/${id}`)
  }
})

test('report edits invalidate old results and workflow periods only change explicitly', async ({ page }) => {
  await enter(page)
  const id = await upload(page, 'cycle2-report.csv', 'Date,Amount\n2026-01-05,10\n2026-02-05,50\n')
  let workflow = ''
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('link', { name: 'Business reports', exact: true }).click()
    const business = page.getByRole('region', { name: 'Business reporting', exact: true })
    await business.getByLabel('Date', { exact: true }).selectOption('Date')
    await business.getByLabel('Value', { exact: true }).selectOption('Amount')
    await business.getByLabel('Period start', { exact: true }).fill('2026-01-01')
    await business.getByLabel('Period end (exclusive)', { exact: true }).fill('2026-02-01')
    await business.getByRole('button', { name: 'Calculate comparison', exact: true }).click()
    await expect(business.getByLabel('Metric comparison')).toContainText('10')
    await business.getByLabel('Period start', { exact: true }).fill('2026-02-01')
    await expect(business.getByLabel('Metric comparison')).toHaveCount(0)
    await business.getByLabel('Period start', { exact: true }).fill('2026-01-01')
    const saved = await page.request.post('/api/business/workflows', { data: { dataset_id: id, name: 'Saved January reference', config: { metrics: { date_column: 'Date', value_column: 'Amount', period_start: '2026-01-01', period_end: '2026-02-01' } } } })
    workflow = (await saved.json()).id
    await page.reload()
    await page.getByLabel('Period start', { exact: true }).fill('2026-02-01')
    await page.getByLabel('Period end (exclusive)', { exact: true }).fill('2026-03-01')
    await business.getByText('Saved workflows', { exact: true }).click()
    const report = business.locator('.workflow-list > div').filter({ hasText: 'Saved January reference' })
    const running = page.waitForResponse(result => result.url().endsWith(`/api/business/workflows/${workflow}/run`))
    await report.getByRole('button', { name: 'Run on active dataset', exact: true }).click()
    expect((await (await running).json()).result.metrics.current.value).toBe(10)
    await business.getByRole('checkbox', { name: 'Override saved reporting period', exact: true }).check()
    const overriding = page.waitForResponse(result => result.url().endsWith(`/api/business/workflows/${workflow}/run`))
    await report.getByRole('button', { name: 'Run on active dataset', exact: true }).click()
    expect((await (await overriding).json()).result.metrics.current.value).toBe(50)
  } finally { if (workflow) await page.request.delete(`/api/business/workflows/${workflow}`); await page.request.delete(`/api/dataset/${id}`) }
})

test('busy deletion dialog survives Escape and remains retryable after an error', async ({ page }) => {
  await enter(page)
  const id = await upload(page, 'cycle2-delete.csv', 'Value\n1\n')
  let release: (() => void) | undefined
  const pending = new Promise<void>(resolve => { release = resolve })
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('button', { name: 'Delete dataset', exact: true }).click()
    await page.route(`**/api/dataset/${id}`, async route => { if (route.request().method() === 'DELETE') { await pending; await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Temporary test deletion failure' }) }) } else await route.continue() })
    const deleting = page.waitForRequest(request => request.url().endsWith(`/api/dataset/${id}`) && request.method() === 'DELETE')
    await page.getByRole('dialog').getByRole('button', { name: 'Delete dataset', exact: true }).click()
    await deleting
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toBeVisible()
    release!()
    await expect(page.getByRole('alert')).toContainText('Temporary test deletion failure')
    await page.unroute(`**/api/dataset/${id}`)
    await page.getByRole('button', { name: 'Delete dataset', exact: true }).click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  } finally { release?.(); await page.request.delete(`/api/dataset/${id}`, { timeout: 10000 }) }
})

test('cleaning invalidates sibling calculations and a failed refresh can be retried', async ({ page }) => {
  await enter(page)
  const id = await upload(page, 'cycle2-version.csv', 'Date,Amount\n2026-01-05,10\n2026-01-05,10\n')
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    await page.getByLabel('SQL query', { exact: true }).fill('SELECT SUM(Amount) AS total FROM dataset_1')
    await page.getByRole('button', { name: 'Run query', exact: true }).click()
    await expect(page.getByRole('cell', { name: '20', exact: true })).toBeVisible()
    await page.getByRole('link', { name: 'Business reports', exact: true }).click()
    await page.getByLabel('Date', { exact: true }).selectOption('Date')
    await page.getByLabel('Value', { exact: true }).selectOption('Amount')
    await page.getByLabel('Period start', { exact: true }).fill('2026-01-01')
    await page.getByLabel('Period end (exclusive)', { exact: true }).fill('2026-02-01')
    await page.getByRole('button', { name: 'Calculate comparison', exact: true }).click()
    await expect(page.getByLabel('Metric comparison')).toContainText('20')
    await page.getByRole('link', { name: 'Clean data', exact: true }).click()
    await page.route(`**/api/dataset/${id}/eda`, route => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Refresh failed once' }) }))
    await page.getByRole('button', { name: 'Review change', exact: true }).click()
    await page.getByRole('button', { name: 'Apply change', exact: true }).click()
    await expect(page.getByRole('alert')).toContainText('Refresh failed once')
    await page.unroute(`**/api/dataset/${id}/eda`)
    await page.getByRole('button', { name: 'Retry dataset refresh' }).click()
    await page.getByRole('link', { name: 'Overview', exact: true }).click()
    await expect(page.getByLabel('Dataset metrics')).toContainText('Records1')
    await page.getByRole('link', { name: 'Business reports', exact: true }).click()
    await expect(page.getByLabel('Metric comparison')).toHaveCount(0)
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    await expect(page.getByRole('cell', { name: '20', exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: 'Run query', exact: true }).click()
    await expect(page.getByRole('cell', { name: '10', exact: true })).toBeVisible()
    await page.getByRole('link', { name: 'Overview', exact: true }).click()
    await page.route(`**/api/dataset/${id}/report`, route => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Detailed PDF generation failure' }) }))
    await page.getByRole('button', { name: 'PDF report', exact: true }).click()
    await expect(page.getByRole('alert')).toContainText('Detailed PDF generation failure')
  } finally { await page.request.delete(`/api/dataset/${id}`) }
})

test('pending report submission is guarded and job polling recovers', async ({ page }) => {
  await enter(page)
  const id = await upload(page, 'cycle2-job.csv', 'Amount\n1\n')
  let release: (() => void) | undefined
  const pending = new Promise<void>(resolve => { release = resolve })
  let submissions = 0
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.route('**/api/jobs', async route => {
      if (route.request().method() === 'POST') { submissions += 1; await pending; await route.fulfill({ status: 202, contentType: 'application/json', body: '{}' }) }
      else await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Temporary job polling failure' }) })
    })
    await page.getByRole('link', { name: 'Jobs & activity', exact: true }).click()
    await expect(page.getByRole('alert')).toContainText('Temporary job polling failure')
    await page.getByRole('button', { name: 'Generate report in background' }).click()
    await expect(page.getByRole('button', { name: 'Generate report in background' })).toBeDisabled()
    await expect.poll(() => submissions).toBe(1)
    const response = page.waitForResponse(result => result.url().endsWith('/api/jobs') && result.request().method() === 'POST')
    release!()
    await response
    await page.unrouteAll({ behavior: 'wait' })
    await expect(page.getByRole('alert')).toHaveCount(0)
    await page.setViewportSize({ width: 390, height: 844 })
    await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
    await page.locator('#app-navigation').getByRole('button', { name: 'Close navigation', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Open navigation', exact: true })).toBeFocused()
  } finally { release?.(); await page.request.delete(`/api/dataset/${id}`) }
})

test('an expired session returns the user to sign-in instead of leaving stale authenticated screens', async ({ page }) => {
  test.skip(!process.env.EDA_TEST_PASSWORD, 'Requires isolated authenticated deployment')
  await enter(page)
  await page.route('**/api/dataset', route => route.fulfill({ status: 401, contentType: 'application/json', body: JSON.stringify({ detail: 'Session expired' }) }))
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Sign in to Stratum Analytics' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Accounts and access', exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'New here? Create an account', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Create your account' })).toBeVisible()
  await expect(page.getByLabel('Confirm password', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Already have an account? Sign in', exact: true }).click()
  await page.route('**/api/auth/login', route => route.fulfill({ status: 401, contentType: 'application/json', body: JSON.stringify({ detail: 'Username or password is incorrect.' }) }))
  await page.getByLabel('Username', { exact: true }).fill('incorrect-account')
  await page.getByLabel('Password', { exact: true }).fill('incorrect-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Username or password is incorrect.')
})

test('quality evidence preserves distinct original column names with the same readable title', async ({ page }) => {
  await enter(page)
  const id = await upload(page, 'cycle2-column-identity.csv', 'customer_id,customer id\n,kept-value\n')
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('link', { name: 'Business reports', exact: true }).click()
    const business = page.getByRole('region', { name: 'Business reporting', exact: true })
    await business.getByText('Data-quality rules', { exact: true }).click()
    await business.getByLabel('Column', { exact: true }).selectOption('customer_id')
    await business.getByRole('button', { name: 'Check records', exact: true }).click()
    await business.getByText('Record 1 details', { exact: true }).first().click()
    await expect(business.getByRole('columnheader', { name: 'customer_id', exact: true })).toBeVisible()
    await expect(business.getByRole('columnheader', { name: 'customer id', exact: true })).toBeVisible()
    await expect(business.getByRole('cell', { name: 'kept-value', exact: true })).toBeVisible()
  } finally { await page.request.delete(`/api/dataset/${id}`) }
})

test('deleting a join source clears its preview and requires a new source selection', async ({ page }) => {
  await enter(page)
  const left = await upload(page, 'cycle2-join-left.csv', 'Id,Value\nx,10\n')
  const right = await upload(page, 'cycle2-join-right.csv', 'Id,Label\nx,First\n')
  try {
    await page.reload()
    await page.getByRole('link', { name: 'Join datasets', exact: true }).click()
    const join = page.getByRole('region', { name: 'Join datasets', exact: true })
    await join.getByLabel('Left dataset', { exact: true }).selectOption(left)
    await join.getByLabel('Right dataset', { exact: true }).selectOption(right)
    await join.getByLabel('Left key', { exact: true }).selectOption('Id')
    await join.getByLabel('Right key', { exact: true }).selectOption('Id')
    await join.getByRole('button', { name: 'Preview join', exact: true }).click()
    await expect(join.getByRole('button', { name: 'Confirm and create joined dataset' })).toBeVisible()
    await page.getByLabel('Active dataset').selectOption(right)
    await page.getByRole('button', { name: 'Delete dataset', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Delete dataset', exact: true }).click()
    await expect(join.getByRole('button', { name: 'Confirm and create joined dataset' })).toHaveCount(0)
    await expect(join.getByLabel('Right dataset', { exact: true })).toHaveValue('')
  } finally { await page.request.delete(`/api/dataset/${left}`); if ((await page.request.get(`/api/dataset/${right}/info`)).ok()) await page.request.delete(`/api/dataset/${right}`) }
})
