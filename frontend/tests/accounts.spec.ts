import { expect, test } from '@playwright/test'

test('administrator shares a dataset with an isolated read-only account', async ({ page }) => {
  test.skip(!process.env.EDA_TEST_PASSWORD, 'Run against an isolated authenticated deployment with EDA_TEST_PASSWORD')
  page.setDefaultTimeout(10000)
  const username = `viewer_${Date.now()}`
  const password = 'isolated-viewer-password'
  async function login(name: string, secret: string) {
    await page.getByLabel('Username', { exact: true }).fill(name)
    await page.getByLabel('Password', { exact: true }).fill(secret)
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Accounts and access', exact: true })).toBeVisible()
    await page.getByRole('link', { name: 'Overview', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Analytics overview' })).toBeVisible()
  }
  await page.goto('/#signin')
  await expect(page.getByRole('heading', { name: /^(Analytics overview|Sign in to Stratum Analytics)$/ })).toBeVisible()
  if (await page.getByRole('heading', { name: 'Sign in to Stratum Analytics' }).isVisible()) {
    await login(process.env.EDA_TEST_USERNAME || 'analyst', process.env.EDA_TEST_PASSWORD!)
  }
  const uploaded = await page.request.post('/api/dataset/upload', { multipart: {
    file: { name: 'shared-test.csv', mimeType: 'text/csv', buffer: Buffer.from('Name,Amount\nShared,42\n') },
  } })
  expect(uploaded.status()).toBe(201)
  const ownerId = (await uploaded.json()).id
  try {
    await page.reload()
    await page.getByLabel('Active dataset').selectOption(ownerId)
    await page.getByRole('button', { name: 'Accounts and access', exact: true }).click()
    await page.getByLabel('Username', { exact: true }).fill(username)
    await page.getByLabel('Password', { exact: true }).fill(password)
    await page.getByLabel('Role', { exact: true }).selectOption('viewer')
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByRole('status')).toContainText('Account created')
    const user = page.locator('.workflow-list > div').filter({ hasText: username })
    const shared = page.waitForResponse(response => response.url().includes('/api/auth/users/') && response.url().endsWith('/datasets'))
    await user.getByRole('button', { name: 'Share active working copy' }).click()
    expect((await shared).status()).toBe(201)
    const ownerSession = await (await page.request.get('/api/auth/session')).json()
    const ownerDraft = `eda-draft:v1:${ownerSession.user.id}:report:test`
    await page.evaluate(key => { localStorage.setItem(key, 'private notes'); localStorage.setItem('eda-draft:v1:other-account:sql', 'other account'); localStorage.setItem('unrelated-app', 'keep') }, ownerDraft)
    await page.getByRole('button', { name: 'Sign out', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Sign in to Stratum Analytics' })).toBeVisible()
    expect(await page.evaluate(key => localStorage.getItem(key), ownerDraft)).toBeNull()
    expect(await page.evaluate(() => localStorage.getItem('eda-draft:v1:other-account:sql'))).toBe('other account')
    expect(await page.evaluate(() => localStorage.getItem('unrelated-app'))).toBe('keep')
    await login(username, password)
    await expect(page.getByRole('link', { name: 'SQL workspace', exact: true })).toHaveCount(0)
    await page.goto('/#sql')
    await expect(page.getByRole('heading', { level: 1, name: 'Analytics overview' })).toBeVisible()
    await expect(page.getByLabel('Dataset metrics')).toContainText('1')
    await expect(page.getByRole('button', { name: 'Upload CSV', exact: true })).toBeDisabled()
    await expect(page.getByRole('button', { name: 'Delete dataset', exact: true })).toBeDisabled()
    expect((await page.request.get(`/api/dataset/${ownerId}/info`)).status()).toBe(404)
    expect((await page.request.delete(`/api/dataset/${ownerId}`)).status()).toBe(403)
  } finally {
    await page.request.post('/api/auth/login', { data: {
      username: process.env.EDA_TEST_USERNAME || 'analyst', password: process.env.EDA_TEST_PASSWORD,
    } })
    await page.request.delete(`/api/dataset/${ownerId}`)
  }
})
