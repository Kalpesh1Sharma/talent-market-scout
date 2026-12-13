import { expect, test } from '@playwright/test'
import { approval, clarification, makeReport, makeRun, runId } from '../src/test/fixtures'

test.beforeEach(async ({ page, baseURL }) => {
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url())
    if (url.origin !== baseURL || url.pathname.startsWith('/api/')) return route.abort('blockedbyclient')
    return route.continue()
  })
})

test('research enters approval only after a checkpoint reply and reopens after refresh', async ({ page }) => {
  let run = makeRun('awaiting_clarification', clarification)
  let posts = 0
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/health') return route.fulfill({ json: { status: 'ok' }, headers: { 'X-Scout-Mode': 'research' } })
    if (request.method() === 'POST') {
      posts += 1
      if (path === '/api/runs') return route.fulfill({ status: 201, json: run })
      if (path === `/api/runs/${runId}/resume`) {
        const reply = request.postDataJSON()
        if (posts === 2) {
          expect(reply).toEqual({ interaction_id: 'checkpoint-discipline', reply: { type: 'clarification', answers: [{ question_id: 'discipline-id', answer: 'Mechanical Engineer' }] } })
          run = makeRun('awaiting_approval', approval)
        } else {
          expect(reply).toEqual({ interaction_id: 'checkpoint-plan', reply: { type: 'plan_approval', decision: 'approve' } })
          run = makeRun('collection_complete', null, 'ready')
        }
        return route.fulfill({ json: run })
      }
    }
    if (path === `/api/runs/${runId}`) return route.fulfill({ json: run })
    if (path === `/api/runs/${runId}/pending`) return route.fulfill({ json: run.pending })
    await route.abort('blockedbyclient')
  })

  await page.goto('/')
  await page.getByRole('button', { name: /Engineer.*Texas/ }).click()
  await expect(page.getByLabel(/Role or job title/)).toHaveValue('Engineer')
  expect(posts).toBe(0)
  await page.getByRole('button', { name: 'Start research' }).click()
  await expect(page).toHaveURL(new RegExp(`/research/${runId}$`))
  await page.getByRole('radio', { name: 'Mechanical Engineer' }).check()
  await page.getByRole('button', { name: 'Submit answers' }).click()
  await expect(page.getByRole('heading', { name: 'Review the proposed search' })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Review the proposed search' })).toBeVisible()
  expect(posts).toBe(2)
  await page.getByRole('button', { name: 'Approve search' }).click()
  await expect(page.getByRole('link', { name: 'Open market brief' })).toBeVisible()
  expect(posts).toBe(3)
})

test('mobile navigation opens a saved brief with missing compensation and uses the requested version after refresh', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === '/api/health') return route.fulfill({ json: { status: 'ok' }, headers: { 'X-Scout-Mode': 'read-only' } })
    if (url.pathname === `/api/runs/${runId}/report` && route.request().method() === 'GET') {
      return route.fulfill({ json: makeReport(Number(url.searchParams.get('version') ?? 2)) })
    }
    await route.abort('blockedbyclient')
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Open navigation' }).click()
  await page.getByRole('dialog').getByRole('link', { name: 'Reports' }).click()
  await page.getByLabel('Open a report by ID').fill(runId)
  await page.getByRole('button', { name: 'Open report' }).click()
  await expect(page.getByRole('heading', { name: 'Mechanical Engineer', level: 1 })).toBeVisible()
  await expect(page.getByText('Insufficient comparable salary evidence')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Regenerate' })).toHaveCount(0)
  await page.getByLabel('Report version').selectOption('1')
  await expect(page.getByText('Ready · Version 1')).toBeVisible()
  await page.reload()
  await expect(page.getByText('Ready · Version 1')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Download JSON' })).toHaveAttribute('href', /version=1$/)
  expect(await page.locator('body').evaluate((body) => body.scrollWidth)).toBeLessThanOrEqual(390)
})

test('public demo discovers saved reports without a UUID and lists only installed versions', async ({ page }) => {
  let installed = false
  const report = makeReport(3)
  report.analysis.quality.provenance = { live: 0, cached: 0, mock: 17 }
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === '/api/health') {
      return route.fulfill({ json: { status: 'ok' }, headers: { 'X-Scout-Mode': 'public-demo' } })
    }
    if (url.pathname === '/api/api-contract') {
      return route.fulfill({ contentType: 'text/html', body: '<h1>Scout public API contract</h1>' })
    }
    if (url.pathname === '/api/demo/reports') {
      return route.fulfill({ json: installed ? [{
        run_id: runId,
        role: 'Mechanical Engineer',
        location: 'Texas, US',
        generated_at: report.generated_at,
        versions: [3, 1],
        contains_mock_evidence: true,
      }] : [] })
    }
    if (url.pathname === `/api/runs/${runId}/report` && route.request().method() === 'GET') {
      return route.fulfill({ json: { ...report, version: Number(url.searchParams.get('version') ?? 3) } })
    }
    await route.abort('blockedbyclient')
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'No demonstration reports are available' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Start research' })).toHaveCount(0)
  await page.getByRole('link', { name: 'Inspect the public API contract' }).click()
  await expect(page.getByRole('heading', { name: 'Scout public API contract' })).toBeVisible()
  installed = true
  await page.goto('/')
  await expect(page.getByRole('link', { name: 'Inspect the public API contract' })).toBeVisible()
  await expect(page.getByText(/Texas, US.*Synthetic demonstration/)).toBeVisible()
  await page.getByRole('link', { name: /Mechanical Engineer/ }).click()
  await expect(page.getByText('Synthetic demonstration', { exact: true }).first()).toBeVisible()
  await expect(page.getByText(/contains fictional evidence/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Regenerate' })).toHaveCount(0)
  const version = page.getByLabel('Report version')
  await expect(version.getByRole('option', { name: 'Version 2' })).toHaveCount(0)
  await version.selectOption('1')
  await expect(page.getByText('Ready · Version 1')).toBeVisible()
})
