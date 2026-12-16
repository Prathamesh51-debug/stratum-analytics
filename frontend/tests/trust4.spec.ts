import { mkdir } from 'node:fs/promises'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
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
async function upload(page: Page, name: string, text: string) {
  const response = await page.request.post('/api/dataset/upload', { multipart: { file: { name, mimeType: 'text/csv', buffer: Buffer.from(text) } } })
  expect(response.status()).toBe(201)
  return (await response.json()).id as string
}
test('Excel validation appears inside the app with CSV recovery', async ({ page }) => {
  await enter(page)
  const id = await upload(page, 'validation-export.csv', 'Value\nbad\x01text\nvalid\n')
  try {
    await page.reload(); await page.getByLabel('Active dataset').selectOption(id)
    await page.getByRole('button', { name: 'Excel', exact: true }).or(page.getByRole('link', { name: 'Excel', exact: true })).click()
    await expect(page.getByRole('alert')).toContainText('unsupported Excel/XML character')
    await expect(page.getByRole('link', { name: 'CSV', exact: true })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Analytics overview', exact: true })).toBeVisible()
  } finally { await page.request.delete(`/api/dataset/${id}`) }
})
test('sign out invalidates another tab and prevents private draft recreation', async ({ page, context }) => {
  test.skip(!process.env.EDA_TEST_PASSWORD, 'Needs authenticated isolated instance')
  await enter(page)
  const id = await upload(page, 'cross-tab.csv', 'Value\n7\n')
  const other = await context.newPage()
  try {
    await other.goto('/#sql'); await other.getByLabel('SQL query', { exact: true }).fill('SELECT 42 AS private_note')
    const session = await (await page.request.get('/api/auth/session')).json()
    const key = `eda-draft:v1:${session.user.id}:sql`
    await page.getByRole('button', { name: 'Accounts and access', exact: true }).click()
    await page.getByRole('button', { name: 'Sign out', exact: true }).click()
    await expect(other.getByRole('heading', { name: 'Sign in to Stratum Analytics' })).toBeVisible()
    expect(await other.evaluate(key => localStorage.getItem(key), key)).toBeNull()
  } finally {
    await page.request.post('/api/auth/login', { data: { username: process.env.EDA_TEST_USERNAME || 'analyst', password: process.env.EDA_TEST_PASSWORD } })
    await page.request.delete(`/api/dataset/${id}`); await other.close()
  }
})

test('shared KPI is reconciled, reused in reports and linked to a decision', async ({ page }) => {
  await enter(page)
  const id=await upload(page,'shared-kpi.csv','Date,Entity,Segment,Amount,Status\n2026-01-02,A,North,10,Paid\n2026-02-02,B,South,20,Paid\n2026-02-03,C,North,99,Cancelled\n2026-02-04,D,__missing__,4,Paid\n2026-02-05,E,,6,Paid\n')
  try {
    await page.reload();await page.getByLabel('Active dataset').selectOption(id);await page.getByRole('link',{name:'Metric library',exact:true}).click()
    const library=page.getByRole('region',{name:'Metric library',exact:true})
    await library.getByLabel('Metric name',{exact:true}).fill('Verified paid sales')
    for(const [label,value] of [['Metric date','Date'],['Metric value','Amount'],['Metric segment','Segment'],['Metric status','Status']])await library.getByLabel(label,{exact:true}).selectOption(value)
    await library.getByLabel('Metric included statuses',{exact:true}).fill('Paid')
    const saving=page.waitForResponse(r=>r.url().endsWith('/api/delivery/metrics')&&r.request().method()==='POST');await library.getByRole('button',{name:'Save shared metric',exact:true}).click();const metric=await(await saving).json();expect(metric.id).toBeTruthy()
    const running=page.waitForResponse(r=>r.url().endsWith(`/api/delivery/metrics/${metric.id}/run`));await library.getByRole('button',{name:'Run metric',exact:true}).click();const run=await(await running).json();expect(run.result.current.value).toBe(40)
    await library.getByRole('button',{name:'Inspect contributing records',exact:true}).click();await expect(library.getByRole('cell',{name:'Paid',exact:true})).toHaveCount(4)
    await library.getByLabel('Evidence segment',{exact:true}).selectOption({label:'__missing__'});const drilling=page.waitForResponse(r=>r.url().includes(`/api/delivery/runs/${run.id}/records?`));await library.getByRole('button',{name:'Inspect contributing records',exact:true}).click();const drill=await(await drilling).json();expect(drill.total).toBe(1);expect(drill.rows[0].Amount).toBe(4);await library.getByLabel('Evidence segment',{exact:true}).selectOption('');
    const reconciling=page.waitForResponse(r=>r.url().endsWith(`/api/delivery/runs/${run.id}/reconciliation`));await library.getByRole('button',{name:'Reconcile with SQL',exact:true}).click();const reconciled=await(await reconciling).json();expect(reconciled.matched).toBe(true);expect(reconciled.record_accounting.reconciled).toBe(true)
    await page.getByRole('link',{name:'Overview',exact:true}).click();await page.getByLabel('Overview metric').selectOption(metric.id);await page.getByRole('button',{name:'Run shared KPI',exact:true}).click();await expect(page.getByRole('region',{name:'Saved business KPIs'})).toContainText('4 contributing records')
    await page.getByRole('link',{name:'Business reports',exact:true}).click();await page.getByLabel('Shared metric definition').selectOption(metric.id);await page.getByRole('button',{name:'Use shared metric settings'}).click();await expect(page.getByLabel('Included statuses',{exact:true})).toHaveValue('Paid')
    await mkdir('../.run/screenshots',{recursive:true});await page.screenshot({path:'../.run/screenshots/release4-metric-desktop.png',fullPage:true});
    const decisionTitle=`Review cancellation ${id.slice(0,8)}`;await page.getByRole('link',{name:'Decisions & evidence',exact:true}).click();await page.getByRole('tab',{name:'Decisions & outcomes',exact:true}).click()
    for(const [label,value] of [['Decision title',decisionTitle],['Decision owner','Sales operations'],['Proposed action','Review North cancellations against evidence'],['Expected outcome','Validate the cancellation pattern']])await page.getByLabel(label,{exact:true}).fill(value)
    await page.getByLabel('Decision evidence',{exact:true}).selectOption(run.id)
    const deciding=page.waitForResponse(r=>r.url().endsWith('/api/delivery/decisions')&&r.request().method()==='POST');await page.getByRole('button',{name:'Save decision',exact:true}).click();const decision=await(await deciding).json();expect(decision.evidence_mode).toBe('synthetic');expect(decision.evidence[0].id).toBe(run.id)
    await expect(page.getByRole('heading',{name:decisionTitle,exact:true})).toBeVisible()
    const workflow=await(await page.request.post('/api/business/workflows',{data:{dataset_id:id,name:'Additional evidence',config:{metrics:metric.config}}})).json()
    const workflowRun=await(await page.request.post(`/api/business/workflows/${workflow.id}/run`,{data:{dataset_id:id}})).json()
    const refs=[{kind:'metric_run',id:run.id},{kind:'workflow_run',id:workflowRun.id}]
    const patched=await page.request.patch(`/api/delivery/decisions/${decision.id}`,{data:{title:decision.title,owner:decision.owner,action:decision.action,expected_outcome:decision.expected_outcome,measured_outcome:'',status:'proposed',review_status:'pending',evidence_mode:'synthetic',evidence:refs,expected_revision:decision.revision}});expect(patched.status()).toBe(200)
    await page.locator('.metric-definition-list article').filter({hasText:decisionTitle}).getByRole('button',{name:'Review decision',exact:true}).click()
    await page.getByLabel('Decision title',{exact:true}).fill(decisionTitle+' reviewed');const resaving=page.waitForResponse(r=>r.url().endsWith(`/api/delivery/decisions/${decision.id}`)&&r.request().method()==='PATCH');await page.getByRole('button',{name:'Save decision revision',exact:true}).click();expect((await(await resaving).json()).evidence.map((ref:{kind:string;id:string})=>({kind:ref.kind,id:ref.id}))).toEqual(refs)
    await page.request.delete(`/api/business/workflows/${workflow.id}`)
  }finally{await page.request.delete(`/api/dataset/${id}`)}
})

test('ordered funnel and acceptance package keep demo evidence explicit',async({page})=>{
  await enter(page);const id=await upload(page,'acceptance-events.csv','Date,Entity,Stage\n2026-01-01,A,Lead\n2026-01-02,A,Qualified\n2026-01-03,A,Won\n2026-01-01,B,Lead\n2026-01-02,B,Won\n')
  try{
    await page.reload();await page.getByLabel('Active dataset').selectOption(id);await page.getByRole('link',{name:'Decisions & evidence',exact:true}).click()
    for(const[label,value]of[['Funnel date','Date'],['Funnel entity','Entity'],['Funnel stage','Stage']])await page.getByLabel(label,{exact:true}).selectOption(value)
    await page.getByLabel('Ordered stages',{exact:true}).fill('Lead,Qualified,Won');const calculating=page.waitForResponse(r=>r.url().endsWith('/api/delivery/funnel'));await page.getByRole('button',{name:'Calculate conversion funnel'}).click();const funnel=await(await calculating).json();expect(funnel.stages.map((r:{entities:number})=>r.entities)).toEqual([2,1,1])
    await page.getByRole('tab',{name:'Customer acceptance',exact:true}).click()
    for(const[label,value]of[['Pilot name',`Sales demo ${id.slice(0,8)}`],['Customer or demo workspace','Synthetic sales fixture'],['Pilot owner','Deployment team'],['Requirement','Reconcile paid sales'],['Customer field mapping','Date -> order_date'],['Expected result','Matching totals and documented exclusions']])await page.getByLabel(label,{exact:true}).fill(value)
    const saving=page.waitForResponse(r=>r.url().endsWith('/api/delivery/pilots')&&r.request().method()==='POST');await page.getByRole('button',{name:'Save acceptance package',exact:true}).click();const pilot=await(await saving).json();expect(pilot.evidence_mode).toBe('synthetic');expect(pilot.requirements[0].status).toBe('pending')
    await expect(page.getByRole('heading',{name:`Sales demo ${id.slice(0,8)}`,exact:true})).toBeVisible()
  }finally{await page.request.delete(`/api/dataset/${id}`)}
})

test('administrator offboards an account through the interface',async({page})=>{
  test.skip(!process.env.EDA_TEST_PASSWORD,'Needs authenticated admin');await enter(page);await page.getByRole('button',{name:'Accounts and access',exact:true}).click();const username=`offboard_${Date.now()}`
  await page.getByLabel('Username',{exact:true}).fill(username);await page.getByLabel('Password',{exact:true}).fill('offboarding-test-password');await page.getByRole('button',{name:'Create account',exact:true}).click();await expect(page.getByRole('status')).toContainText('Account created')
  await page.getByText(`Manage access for ${username}`,{exact:true}).click();await page.getByLabel(`Disable ${username}`,{exact:true}).check();await page.getByRole('button',{name:`Save access for ${username}`,exact:true}).click();await expect(page.getByRole('status')).toContainText('Account access updated')
  expect((await page.request.post('/api/auth/login',{data:{username,password:'offboarding-test-password'}})).status()).toBe(401)
})

test('deployment controls refresh PostgreSQL and verify a clean restore',async({page})=>{
  test.skip(!process.env.EDA_TEST_CONNECTOR_SECRET||!process.env.EDA_TEST_PASSWORD,'Needs disposable PostgreSQL');await enter(page);await page.getByRole('link',{name:'Deployment controls',exact:true}).click();await page.getByRole('button',{name:'Check deployment readiness',exact:true}).click();await expect(page.getByRole('region',{name:'Deployment evidence'})).toContainText('Ready')
  await page.getByRole('tab',{name:'Customer connections',exact:true}).click();const profileName=`Acceptance source ${Date.now()}`
  for(const[label,value]of[['Connection name',profileName],['Customer label','Synthetic customer'],['Server secret reference',process.env.EDA_TEST_CONNECTOR_SECRET!],['Unique key columns','id'],['Incremental watermark column','changed'],['Read-only source query','SELECT id, amount, changed FROM audit_sales ORDER BY id'],['Schema contract (column to logical type)','{"id":"text","amount":"number","changed":"number"}']])await page.getByLabel(label,{exact:true}).fill(value)
  const saving=page.waitForResponse(r=>r.url().endsWith('/api/platform/connectors')&&r.request().method()==='POST');await page.getByRole('button',{name:'Save connection profile',exact:true}).click();const profile=await(await saving).json();expect(profile.id).toBeTruthy()
  const card=page.locator('.metric-definition-list article').filter({hasText:profileName})
  const refreshing=page.waitForResponse(r=>r.url().endsWith(`/api/platform/connectors/${profile.id}/refresh`));await card.getByRole('button',{name:'Refresh customer data',exact:true}).click();const first=await(await refreshing).json();expect(first.rows).toBeGreaterThan(0)
  const replaying=page.waitForResponse(r=>r.url().endsWith(`/api/platform/connectors/${profile.id}/refresh`));await card.getByRole('button',{name:'Refresh customer data',exact:true}).click();const replay=await(await replaying).json();expect(replay.replayed).toBe(true);expect(replay.dataset_id).toBe(first.dataset_id)
  await page.getByRole('tab',{name:'Backup & recovery',exact:true}).click();const backing=page.waitForResponse(r=>r.url().endsWith('/api/platform/backups')&&r.request().method()==='POST');await page.getByRole('button',{name:'Create protected backup',exact:true}).click();const backup=await(await backing).json();expect(backup.id).toBeTruthy()
  await page.getByRole('button',{name:'Verify archive checksums',exact:true}).click();await expect(page.getByRole('status')).toContainText('checksums verified');await page.getByLabel('Restore staging name',{exact:true}).fill(`staging-acceptance-${Date.now()}`);await page.getByRole('checkbox',{name:'Create an isolated staging restore; keep the live workspace unchanged',exact:true}).check();await page.getByRole('button',{name:'Verify clean restore',exact:true}).click();await expect(page.getByRole('status')).toContainText('separate staging workspace');await mkdir('../.run/screenshots',{recursive:true});await page.screenshot({path:'../.run/screenshots/release4-deployment-desktop.png',fullPage:true});await page.setViewportSize({width:390,height:844});await expect.poll(async()=>{const rect=await page.locator('#app-navigation').boundingBox();return rect?rect.x+rect.width:0}).toBeLessThanOrEqual(0);await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);await page.screenshot({path:'../.run/screenshots/release4-deployment-mobile.png',fullPage:true})
})

test('recipe revisions can be edited, applied and removed without losing history',async({page})=>{
  await enter(page);const id=await upload(page,'recipe-lifecycle.csv','Value\n3\n3\n4\n');let recipe=''
  try{
    const created=await page.request.post('/api/recipes',{data:{name:'Lifecycle recipe',steps:[{operation:'duplicates'}]}});expect(created.status()).toBe(201);recipe=(await created.json()).id
    await page.reload();await page.getByLabel('Active dataset').selectOption(id);await page.getByRole('link',{name:'Clean data',exact:true}).click();const section=page.getByRole('region',{name:'Cleaning recipes',exact:true});await section.getByLabel('Saved recipe',{exact:true}).selectOption(recipe);await section.getByRole('button',{name:'Edit selected recipe',exact:true}).click()
    const dialog=page.getByRole('dialog',{name:'Edit cleaning recipe',exact:true});await dialog.getByLabel('Edited recipe name',{exact:true}).fill('Lifecycle revision two');await dialog.getByRole('button',{name:'Save recipe revision',exact:true}).click();await expect(dialog).toHaveCount(0)
    await section.getByRole('button',{name:'Preview recipe changes',exact:true}).click();const applying=page.waitForResponse(r=>r.url().endsWith(`/api/recipes/${recipe}/apply`));await section.getByRole('button',{name:'Confirm and apply recipe',exact:true}).click();expect((await applying).request().postDataJSON().expected_recipe_revision).toBe(2);await expect(page.locator('.history')).toContainText('Lifecycle revision two')
    await section.getByRole('button',{name:'Delete selected recipe',exact:true}).click();await page.getByRole('dialog',{name:'Delete cleaning recipe?',exact:true}).getByRole('button',{name:'Confirm recipe deletion',exact:true}).click();await expect(page.getByRole('dialog')).toHaveCount(0);await expect(page.locator('.history')).toContainText('Lifecycle revision two');recipe=''
  }finally{if(recipe)await page.request.delete(`/api/recipes/${recipe}`,{params:{expected_revision:2}});await page.request.delete(`/api/dataset/${id}`)}
})

test('failed readiness keeps the failed checks visible in deployment controls',async({page})=>{
  test.skip(!process.env.EDA_TEST_PASSWORD,'Needs authenticated admin');await enter(page)
  await page.route('**/api/platform/readiness',route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({ready:false,checks:{storage_writable:false,database:true,queue:true,capacity:false}})}))
  await page.getByRole('link',{name:'Deployment controls',exact:true}).click();await page.getByRole('button',{name:'Check deployment readiness',exact:true}).click();await expect(page.getByRole('alert')).toContainText('need attention');await expect(page.getByRole('region',{name:'Deployment evidence',exact:true})).toContainText('Storage writable')
})
