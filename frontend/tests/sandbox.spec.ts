import { readFile } from 'node:fs/promises'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

test.use({ baseURL: 'http://127.0.0.1:5175' })

test.beforeEach(async ({ page, baseURL }) => {
  await page.route('**/*', (route) => new URL(route.request().url()).origin === baseURL
    ? route.continue() : route.abort('blockedbyclient'))
})

async function start(page: Page, preset: RegExp) {
  await page.goto('/')
  await expect(page.getByRole('link', { name: 'Explore saved market briefs' })).toBeVisible()
  await page.getByRole('link', { name: 'Try interactive demo' }).click()
  await page.getByRole('button', { name: preset }).click()
  await page.getByRole('button', { name: 'Start research' }).click()
  await expect(page).toHaveURL(/\/sandbox\/research\/[a-f0-9-]{36}$/)
  return page.url()
}

test('Bangalore runs in the production sandbox and exports its generated evidence', async ({ page }) => {
  const thread = await start(page, /Data Analyst.*Bangalore/)
  await expect(page.getByRole('heading', { name: 'Review the proposed search' })).toBeVisible()
  await expect(page.getByText(/Search the fictional fixtures for Data Analyst/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Edit plan' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Approve search' }).click()
  await expect(page.getByRole('heading', { name: 'Market brief ready' })).toBeVisible()
  await expect(page).toHaveURL(thread)
  await page.getByRole('link', { name: 'Open market brief' }).click()
  await expect(page.getByRole('heading', { name: 'Data Analyst', level: 1 })).toBeVisible()
  await expect(page.getByText(/Synthetic evidence · No live provider calls · Temporary session/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Regenerate' })).toHaveCount(0)
  const download = page.waitForEvent('download')
  await page.getByRole('link', { name: 'Download JSON' }).click()
  const report = JSON.parse(await readFile(await (await download).path(), 'utf8'))
  expect(report.run_id).toBe(thread.split('/').at(-1))
  expect(report.source).toBe('deterministic_sandbox')
  expect(report.analysis.quality.provenance).toEqual({ live: 0, cached: 0, mock: 24 })
  expect(report.salary_recommendation.sample_size).toBe(16)
  expect(await page.evaluate(() => Object.values(localStorage).join('').includes(location.pathname.split('/').at(-2) ?? ''))).toBe(false)
})

test('Texas pauses, resumes the same production thread after reload and exports Markdown', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const thread = await start(page, /Engineer.*Texas/)
  await expect(page.getByText('Which engineering discipline should Scout research?')).toBeVisible()
  await expect(page.getByRole('radio', { name: 'Other answer' })).toHaveCount(0)
  await page.reload()
  await page.getByRole('radio', { name: 'Mechanical Engineer' }).check()
  await page.getByRole('button', { name: 'Submit answers' }).click()
  await expect(page.getByRole('heading', { name: 'Review the proposed search' })).toBeVisible()
  await expect(page).toHaveURL(thread)
  await page.getByRole('button', { name: 'Approve search' }).click()
  await page.getByRole('link', { name: 'Open market brief' }).click()
  await expect(page.getByRole('heading', { name: 'Mechanical Engineer', level: 1 })).toBeVisible()
  await expect(page.getByText('Insufficient comparable salary evidence')).toBeVisible()
  const download = page.waitForEvent('download')
  await page.getByRole('link', { name: 'Download Markdown' }).click()
  expect(await readFile(await (await download).path(), 'utf8')).toContain('Which engineering discipline should Scout research?')
  expect(await page.locator('body').evaluate((body) => body.scrollWidth)).toBeLessThanOrEqual(390)
  await page.context().clearCookies()
  await page.reload()
  await expect(page.getByText(/session expired or the service restarted/)).toBeVisible()
  await expect(page.getByRole('link', { name: 'Download Markdown' })).toHaveCount(0)
})
