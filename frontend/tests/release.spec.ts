import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { mkdir } from 'node:fs/promises'

async function enter(page: Page) {
  page.setDefaultTimeout(12000)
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
async function setupMetric(page: Page, id: string, start = '2026-01-01', end = '2026-03-01') {
  await page.getByLabel('Active dataset').selectOption(id)
  await page.getByRole('link', { name: 'Business reports', exact: true }).click()
  const business = page.getByRole('region', { name: 'Business reporting', exact: true })
  await business.getByLabel('Date', { exact: true }).selectOption('Date')
  await business.getByLabel('Value', { exact: true }).selectOption('Amount')
  await business.getByLabel('Period start', { exact: true }).fill(start)
  await business.getByLabel('Period end (exclusive)', { exact: true }).fill(end)
  return business
}

test('import wizard preserves identifiers, interprets legacy CSV and calendar comparison', async ({ page }) => {
  await enter(page)
  let id = ''
  try {
    await page.getByRole('button', { name: 'Import with preview', exact: true }).click()
    await page.getByLabel('Upload CSV file', { exact: true }).setInputFiles({ name: 'legacy-rides.csv', mimeType: 'text/csv', buffer: Buffer.from('Account;Date;Amount;City\n1.00;31/01/2026;10;Café\n1.0;01/02/2026;20;Lyon\n', 'latin1') })
    const dialog = page.getByRole('dialog', { name: 'Import CSV with preview' })
    await dialog.getByLabel('Delimiter', { exact: true }).selectOption('semicolon')
    await dialog.getByLabel('Encoding', { exact: true }).selectOption('cp1252')
    await dialog.getByLabel('Date format', { exact: true }).selectOption('%d/%m/%Y')
    await dialog.getByRole('button', { name: 'Preview import', exact: true }).click()
    await dialog.getByLabel('Import type for Account', { exact: true }).selectOption('text')
    await dialog.getByLabel('Import type for Date', { exact: true }).selectOption('date')
    await expect(dialog.getByRole('button', { name: 'Confirm import', exact: true })).toBeDisabled()
    await dialog.getByRole('button', { name: 'Refresh import preview' }).click()
    await expect(dialog.getByRole('cell', { name: 'Café', exact: true })).toBeVisible()
    const committing = page.waitForResponse(response => response.url().endsWith('/api/import/commit'))
    await dialog.getByRole('button', { name: 'Confirm import', exact: true }).click()
    const imported = await committing
    expect(imported.status()).toBe(201)
    id = (await imported.json()).id
    await expect(page.getByLabel('Active dataset')).toHaveValue(id)
    const business = await setupMetric(page, id, '2026-02-01', '2026-03-01')
    await business.getByLabel('Comparison mode', { exact: true }).selectOption('previous_month')
    const compared = page.waitForResponse(response => response.url().endsWith('/api/business/metrics'))
    await business.getByRole('button', { name: 'Calculate comparison', exact: true }).click()
    const result = await (await compared).json()
    expect(result.current.value).toBe(20); expect(result.previous.value).toBe(10)
    await page.getByRole('link', { name: 'Data preview', exact: true }).click()
    await expect(page.getByRole('cell', { name: '1.00', exact: true })).toBeVisible()
    await expect(page.getByRole('cell', { name: '1.0', exact: true })).toBeVisible()
  } finally { if (id) await page.request.delete(`/api/dataset/${id}`) }
})

test('report drafts, revisions, run comparison, quality gates and complete PDF work together', async ({ page }) => {
  test.setTimeout(120000)
  await enter(page)
  const id = await upload(page, 'release-report.csv', 'Date,Customer,Amount\n2026-01-05,A,10\n2026-02-05,A,20\n2026-02-06,B,\n')
  const other = await upload(page, 'other-dataset.csv', 'Value\n1\n')
  let workflow = ''
  try {
    await page.reload()
    const business = await setupMetric(page, id)
    await business.getByLabel('Customer / entity', { exact: true }).selectOption('Customer')
    await business.getByLabel('Report name', { exact: true }).fill('Release operational report')
    await business.getByRole('checkbox', { name: 'Cohort retention', exact: true }).check()
    await business.getByText('Data-quality rules', { exact: true }).click()
    await business.getByLabel('Column', { exact: true }).selectOption('Amount')
    await business.getByRole('button', { name: 'Add rule to report', exact: true }).click()
    await business.getByRole('checkbox', { name: 'Block PDF publication if quality checks fail' }).check()
    await page.getByLabel('Active dataset').selectOption(other)
    await page.getByLabel('Active dataset').selectOption(id)
    await expect(business.getByLabel('Report name', { exact: true })).toHaveValue('Release operational report')
    await page.reload()
    await expect(business.getByLabel('Report name', { exact: true })).toHaveValue('Release operational report')
    await expect(business.getByRole('checkbox', { name: 'Cohort retention', exact: true })).toBeChecked()
    const saving = page.waitForResponse(response => response.url().endsWith('/api/business/workflows') && response.request().method() === 'POST')
    await business.getByRole('button', { name: 'Save reusable report', exact: true }).click()
    const definition = await (await saving).json(); workflow = definition.id
    await business.getByText('Saved workflows', { exact: true }).click()
    const report = business.locator('.workflow-list > div').filter({ hasText: 'Release operational report' })
    const firstRunning = page.waitForResponse(response => response.url().endsWith(`/api/business/workflows/${workflow}/run`))
    await report.getByRole('button', { name: 'Run on active dataset', exact: true }).click()
    const firstRun = await (await firstRunning).json()
    expect(firstRun.quality_gate.blocked).toBe(true)
    await business.getByRole('button', { name: 'View report run history' }).click()
    await expect(business.getByRole('button', { name: 'Download business PDF', exact: true })).toBeDisabled()
    const affected = page.waitForEvent('download')
    await business.getByRole('button', { name: 'Download affected records', exact: true }).click()
    expect((await affected).suggestedFilename()).toBe('quality-exceptions.csv')
    expect((await page.request.get(`/api/business/runs/${firstRun.id}/pdf`)).status()).toBe(409)
    await report.getByRole('button', { name: 'Load report for editing' }).click()
    await business.getByLabel('Period start', { exact: true }).fill('2026-02-01')
    const updating = page.waitForResponse(response => response.url().endsWith(`/api/business/workflows/${workflow}`) && response.request().method() === 'PATCH')
    await business.getByRole('button', { name: 'Save new report revision', exact: true }).click()
    expect((await (await updating).json()).definition_revision).toBe(2)
    await report.getByRole('button', { name: 'View definition versions' }).click()
    await expect(business.getByRole('region', { name: 'Report definition versions' })).toContainText('Definition revision')
    const secondRunning = page.waitForResponse(response => response.url().endsWith(`/api/business/workflows/${workflow}/run`))
    await report.getByRole('button', { name: 'Run on active dataset', exact: true }).click()
    const secondRun = await (await secondRunning).json()
    await business.getByRole('button', { name: 'View report run history' }).click()
    await business.getByLabel('Baseline run', { exact: true }).selectOption(firstRun.id)
    await business.getByLabel('Comparison run', { exact: true }).selectOption(secondRun.id)
    const comparing = page.waitForResponse(response => response.url().includes('/api/business/runs/compare?'))
    await business.getByRole('button', { name: 'Compare selected runs', exact: true }).click()
    expect((await (await comparing).json()).diffs.metrics.some((row: { delta?: number }) => row.delta === -10)).toBe(true)
    const clean = await page.request.post(`/api/dataset/${id}/clean`, { data: { operation: 'median', column: 'Amount', confirmed: true } })
    expect(clean.status()).toBe(200)
    await page.reload()
    await business.getByText('Saved workflows', { exact: true }).click()
    const passing = page.waitForResponse(response => response.url().endsWith(`/api/business/workflows/${workflow}/run`))
    await report.getByRole('button', { name: 'Run on active dataset', exact: true }).click()
    const passedRun = await (await passing).json(); expect(passedRun.quality_gate.blocked).toBe(false)
    await business.getByRole('button', { name: 'View report run history' }).click()
    const passedCard = business.locator('.report-runs article').filter({ hasText: 'Quality gate passed.' })
    const pdf = page.waitForEvent('download')
    await passedCard.getByRole('button', { name: 'Download business PDF', exact: true }).click()
    expect((await pdf).suggestedFilename()).toBe('business-report.pdf')
    await mkdir('../.run/screenshots', { recursive: true })
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({ path: '../.run/screenshots/release-report-desktop.png', fullPage: true })
    await page.setViewportSize({ width: 390, height: 844 })
    await expect.poll(async () => { const rect = await page.locator('#app-navigation').boundingBox(); return rect ? rect.x + rect.width : 0 }).toBeLessThanOrEqual(0)
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    await page.screenshot({ path: '../.run/screenshots/release-report-mobile.png', fullPage: true })
  } finally { if (workflow) await page.request.delete(`/api/business/workflows/${workflow}`); for (const dataset of [id, other]) await page.request.delete(`/api/dataset/${dataset}`) }
})

test('saved cleaning recipe previews, applies atomically and supports undo on another dataset', async ({ page }) => {
  await enter(page)
  const csv = 'Name,Amount\nA,10\nA,10\nB,20\n'
  const first = await upload(page, 'recipe-source.csv', csv)
  const second = await upload(page, 'recipe-target.csv', csv)
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(first)
    await page.getByRole('link', { name: 'Clean data', exact: true }).click()
    await page.getByRole('button', { name: 'Review change', exact: true }).click()
    await page.getByRole('button', { name: 'Apply change', exact: true }).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(page.locator('.history')).toContainText('Remove duplicate rows')
    const recipes = page.getByRole('region', { name: 'Cleaning recipes' })
    await recipes.getByLabel('Recipe name', { exact: true }).fill('Deduplicate monthly data')
    await expect(recipes.getByLabel('Recipe name', { exact: true })).toHaveValue('Deduplicate monthly data')
    await expect(page.locator('.history')).toContainText('Remove duplicate rows')
    await expect(recipes.getByLabel('Recipe name', { exact: true })).toHaveValue('Deduplicate monthly data')
    const saving = page.waitForResponse(response => response.url().endsWith('/api/recipes') && response.request().method() === 'POST')
    await recipes.getByRole('button', { name: 'Save applied steps as recipe' }).click()
    const recipeResponse = await saving
    expect(recipeResponse.request().postDataJSON().name).toBe('Deduplicate monthly data')
    const savedRecipe = await recipeResponse.json(); expect(savedRecipe.name).toBe('Deduplicate monthly data')
    const recipeId = savedRecipe.id
    await page.getByLabel('Active dataset').selectOption(second)
    await recipes.getByLabel('Saved recipe', { exact: true }).selectOption(recipeId)
    const previewing = page.waitForResponse(response => response.url().endsWith(`/api/recipes/${recipeId}/preview`))
    await recipes.getByRole('button', { name: 'Preview recipe changes' }).click()
    const preview = await (await previewing).json(); expect(preview.before.rows).toBe(3); expect(preview.after.rows).toBe(2)
    await recipes.getByRole('button', { name: 'Confirm and apply recipe' }).click()
    await expect(page.locator('.history')).toContainText('Apply recipe: Deduplicate monthly data')
    await page.getByRole('button', { name: 'Undo last change', exact: true }).click()
    const undoing=page.waitForResponse(response=>response.url().endsWith(`/api/dataset/${second}/undo`)&&response.request().method()==='POST')
    await page.getByRole('button', { name: 'Confirm undo', exact: true }).click()
    expect((await undoing).status()).toBe(200)
    await expect(page.getByRole('dialog')).toHaveCount(0)
    expect((await (await page.request.get(`/api/dataset/${second}/info`)).json()).rows).toBe(3)
  } finally { for (const id of [first, second]) await page.request.delete(`/api/dataset/${id}`) }
})

test('SQL settings lock, drafts recover and concurrent deletion preserves a new result', async ({ page }) => {
  await enter(page)
  const first = await upload(page, 'race-source.csv', 'Value\n10\n')
  const second = await upload(page, 'race-other.csv', 'Value\n20\n')
  let materialized = ''
  let releaseSql: (() => void) | undefined, releaseDelete: (() => void) | undefined
  const sqlHold = new Promise<void>(resolve => { releaseSql = resolve }), deleteHold = new Promise<void>(resolve => { releaseDelete = resolve })
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(first)
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    await page.getByLabel('SQL query', { exact: true }).fill('SELECT Value FROM dataset_1')
    await page.getByLabel('Analysis name', { exact: true }).fill('Recovered race result')
    await page.getByRole('checkbox', { name: 'Open result as a new dataset' }).check()
    await page.reload()
    await expect(page.getByLabel('SQL query', { exact: true })).toHaveValue('SELECT Value FROM dataset_1')
    await expect(page.getByLabel('Analysis name', { exact: true })).toHaveValue('Recovered race result')
    await expect(page.getByRole('checkbox', { name: 'race-source.csv dataset_1', exact: true })).toBeChecked()
    await page.route('**/api/sql/query', async route => { const response = await route.fetch(); materialized = (await response.json()).dataset.id; await sqlHold; await route.fulfill({ response }) })
    await page.route(`**/api/dataset/${first}`, async route => { if (route.request().method() === 'DELETE') { const response = await route.fetch(); await deleteHold; await route.fulfill({ response }) } else await route.continue() })
    await page.getByRole('button', { name: 'Run query', exact: true }).click()
    await expect(page.getByLabel('Analysis name', { exact: true })).toBeDisabled()
    await expect(page.getByRole('checkbox', { name: 'Open result as a new dataset' })).toBeDisabled()
    await expect.poll(() => materialized).not.toBe('')
    await page.getByRole('button', { name: 'Delete dataset', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Delete dataset', exact: true }).click()
    releaseSql!()
    await expect(page.getByLabel('Active dataset')).toHaveValue(materialized)
    releaseDelete!()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(page.getByLabel('Active dataset')).toHaveValue(materialized)
    await expect(page.getByLabel('Active dataset').locator(`option[value="${materialized}"]`)).toHaveCount(1)
  } finally { releaseSql?.(); releaseDelete?.(); await page.unrouteAll({ behavior: 'wait' }); for (const id of [first, second, materialized].filter(Boolean)) await page.request.delete(`/api/dataset/${id}`) }
})

test('successful join consumes its creation confirmation', async ({ page }) => {
  await enter(page)
  const left = await upload(page, 'complete-join-left.csv', 'Id,Value\nx,10\n')
  const right = await upload(page, 'complete-join-right.csv', 'Id,Label\nx,First\n')
  let derived = ''
  try {
    await page.reload()
    await page.getByRole('link', { name: 'Join datasets', exact: true }).click()
    const join = page.getByRole('region', { name: 'Join datasets', exact: true })
    await join.getByLabel('Left dataset', { exact: true }).selectOption(left)
    await join.getByLabel('Right dataset', { exact: true }).selectOption(right)
    await join.getByLabel('Left key', { exact: true }).selectOption('Id')
    await join.getByLabel('Right key', { exact: true }).selectOption('Id')
    await join.getByRole('button', { name: 'Preview join', exact: true }).click()
    const creating = page.waitForResponse(response => response.url().endsWith('/api/business/join'))
    await join.getByRole('button', { name: 'Confirm and create joined dataset' }).click()
    derived = (await (await creating).json()).dataset.id
    await page.getByRole('link', { name: 'Join datasets', exact: true }).click()
    await expect(join.getByRole('button', { name: 'Confirm and create joined dataset' })).toHaveCount(0)
    await expect(join.getByRole('status')).toContainText('confirmation has been consumed')
  } finally { for (const id of [left, right, derived].filter(Boolean)) await page.request.delete(`/api/dataset/${id}`) }
})


test('pristine recovered SQL draft follows the active source and corrupt drafts recover safely', async ({ page }) => {
  await enter(page)
  const id = await upload(page, 'draft-initialization.csv', 'Value\n7\n')
  try {
    const session = await (await page.request.get('/api/auth/session')).json()
    const key = `eda-draft:v1:${session.user.id}:sql`
    await page.evaluate(key => localStorage.setItem(key, JSON.stringify({ version: 1, data: { source: 'uploads', selected: [], query: 'SELECT * FROM dataset_1 LIMIT 100', name: 'Saved analysis', materialize: false, loadedId: '', edited: false } })), key)
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    await expect(page.getByRole('checkbox', { name: /draft-initialization.csv/ })).toBeChecked()
    await page.evaluate(key => localStorage.setItem(key, '{invalid json'), key)
    await page.reload()
    await expect(page.getByRole('checkbox', { name: /draft-initialization.csv/ })).toBeChecked()
    await page.getByRole('button', { name: 'Run query', exact: true }).click()
    await expect(page.getByRole('region', { name: 'SQL workspace', exact: true })).toContainText('1 result rows')
  } finally { await page.request.delete(`/api/dataset/${id}`) }
})

test('unavailable draft storage warns without losing current editing or SQL execution', async ({ page }) => {
  await enter(page)
  const id = await upload(page, 'draft-storage.csv', 'Value\n9\n')
  try {
    await page.addInitScript(() => {
      const original = Storage.prototype.setItem
      Storage.prototype.setItem = function (key, value) { if (key.startsWith('eda-draft:')) throw new DOMException('Device draft storage is full', 'QuotaExceededError'); return original.call(this, key, value) }
    })
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
    await page.getByLabel('SQL query', { exact: true }).fill('SELECT Value FROM dataset_1')
    await expect(page.getByRole('alert')).toContainText('Device draft storage is full')
    await page.getByRole('button', { name: 'Run query', exact: true }).click()
    await expect(page.getByRole('region', { name: 'SQL workspace', exact: true })).toContainText('1 result rows')
  } finally { await page.request.delete(`/api/dataset/${id}`) }
})

test('editing notes preserves separate saved cohort settings across reload', async ({ page }) => {
  await enter(page)
  const id = await upload(page, 'separate-cohorts.csv', 'Date,Customer,Amount,Signup\n2026-01-05,A,10,2025-12-01\n')
  let workflow = ''
  try {
    const metrics = { date_column: 'Date', value_column: 'Amount', period_start: '2026-01-01', period_end: '2026-03-01' }
    const cohorts = { ...metrics, date_column: 'Signup', entity_column: 'Customer', period_start: '2025-12-01' }
    const created = await page.request.post('/api/business/workflows', { data: { dataset_id: id, name: 'Distinct analyses', config: { metrics, cohorts } } })
    expect(created.status()).toBe(201); workflow = (await created.json()).id
    const original = (await (await page.request.get(`/api/business/workflows/${workflow}`)).json()).config.cohorts
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('link', { name: 'Business reports', exact: true }).click()
    const business = page.getByRole('region', { name: 'Business reporting', exact: true })
    await business.getByText('Saved workflows', { exact: true }).click()
    await business.locator('.workflow-list > div').filter({ hasText: 'Distinct analyses' }).getByRole('button', { name: 'Load report for editing' }).click()
    await expect(business.getByRole('checkbox', { name: 'Preserve saved cohort settings separately' })).toBeChecked()
    await page.reload()
    await expect(business.getByRole('checkbox', { name: 'Preserve saved cohort settings separately' })).toBeChecked()
    await business.getByLabel('Report name', { exact: true }).fill('Updated notes')
    const updating = page.waitForResponse(response => response.url().endsWith(`/api/business/workflows/${workflow}`) && response.request().method() === 'PATCH')
    await business.getByRole('button', { name: 'Save new report revision', exact: true }).click()
    const updated = await (await updating).json()
    expect(updated.config.cohorts).toEqual(original)
    expect(updated.config.metrics.date_column).toBe('Date')
    expect(updated.definition_revision).toBe(2)
  } finally { if (workflow) await page.request.delete(`/api/business/workflows/${workflow}`); await page.request.delete(`/api/dataset/${id}`) }
})
