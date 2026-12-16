import { expect, test } from '@playwright/test'

// Override the suite's administrator Basic credentials with an unauthenticated identity.
test.use({ httpCredentials: { username: '', password: '' } })

test('anonymous visitors see the product home and can explore without uploading', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'From raw data to a decision you can explain.' })).toBeVisible()
  expect((await page.request.get('/api/dataset')).status()).toBe(401)
  await page.getByRole('button', { name: 'Explore a sample', exact: true }).first().click()
  await page.getByRole('button', { name: 'Orders', exact: true }).click()
  await expect(page.getByText('West leads on orders.', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Upload a CSV', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Sign in to Stratum Analytics' })).toBeVisible()
  await page.getByRole('button', { name: 'Back to home' }).click()
  await expect(page.getByRole('heading', { name: 'From raw data to a decision you can explain.' })).toBeVisible()
})

test('new accounts get a private analyst workspace and can configure their own database', async ({ page }) => {
  await page.goto('/#signup')
  await expect(page.getByRole('heading', { name: 'Create your account' })).toBeVisible()
  await expect(page.getByLabel('Username', { exact: true })).toBeVisible()
  await page.getByLabel('Username', { exact: true }).fill(`public-${Date.now()}`)
  await page.getByLabel('Password', { exact: true }).fill('isolated-signup-test-password')
  await page.getByLabel('Confirm password', { exact: true }).fill('isolated-signup-test-password')
  await page.getByRole('button', { name: 'Create account', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Analytics overview' })).toBeVisible()
  const session = await (await page.request.get('/api/auth/session')).json()
  expect(session.user.role).toBe('analyst')
  expect((await page.request.get('/api/dataset')).status()).toBe(200)
  expect(await (await page.request.get('/api/dataset')).json()).toEqual([])
  expect((await page.request.get('/api/auth/users')).status()).toBe(403)
  await page.getByRole('link', { name: 'SQL workspace', exact: true }).click()
  await page.getByLabel('Source', { exact: true }).selectOption('postgres')
  const dsn = 'postgresql://reader:dummy-session-password@127.0.0.1/reporting'
  await page.getByLabel('PostgreSQL connection string').fill(dsn)
  const localContents = await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }))
  expect(localContents).not.toContain('dummy-session-password')
  await page.getByRole('button', { name: 'Test connection', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Internal addresses')
  await page.getByRole('button', { name: 'Clear credentials', exact: true }).click()
  await expect(page.getByLabel('PostgreSQL connection string')).toHaveValue('')
})

test('public home fits a narrow viewport and has keyboard-accessible navigation', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'From raw data to a decision you can explain.' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.getByRole('button', { name: 'Open menu' }).click()
  await page.getByRole('navigation', { name: 'Mobile public navigation' }).getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Sign in to Stratum Analytics' })).toBeVisible()
})
