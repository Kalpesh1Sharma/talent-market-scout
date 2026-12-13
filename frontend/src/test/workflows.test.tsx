import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { App } from '../App'
import { approval, clarification, followup, makeReport, makeRun, runId } from './fixtures'

function app(path = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></QueryClientProvider>)
}

function transport(handler: (url: URL, method: string, body?: unknown) => Response | Promise<Response>) {
  const mock = vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://localhost')
    url.pathname = url.pathname.replace(/^\/api/, '')
    return Promise.resolve(url.pathname === '/health'
      ? Response.json({ status: 'ok' }, { headers: { 'X-Scout-Mode': 'research' } })
      : handler(url, init?.method ?? 'GET', init?.body ? JSON.parse(String(init.body)) as unknown : undefined))
  })
  vi.stubGlobal('fetch', mock)
  return mock
}

describe('research', () => {
  it('validates the title and currency and serializes a scoped request only after explicit submission', async () => {
    const start = vi.fn()
    transport((url, method, body) => {
      if (url.pathname === '/runs' && method === 'POST') {
        start(body)
        return Response.json(makeRun('awaiting_clarification', clarification), { status: 201 })
      }
      if (url.pathname.endsWith('/pending')) return Response.json(clarification)
      if (url.pathname === `/runs/${runId}`) return Response.json(makeRun('awaiting_clarification', clarification))
      throw new Error(`Unexpected request ${method} ${url.pathname}`)
    })
    const user = userEvent.setup()
    app()
    await user.click(screen.getByRole('button', { name: 'Start research' }))
    expect(screen.getByText('Enter a role to start your research.')).toBeVisible()
    await user.click(screen.getByRole('button', { name: /Data Analyst.*Bangalore/ }))
    expect(screen.getByLabelText(/Role or job title/)).toHaveValue('Data Analyst')
    expect(start).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: /Search preferences/ }))
    await user.type(screen.getByLabelText('Seniority'), ' Senior ')
    await user.selectOptions(screen.getByLabelText('Work arrangement'), 'hybrid')
    await user.type(screen.getByLabelText('Required skills'), 'SQL, Tableau, SQL')
    await user.type(screen.getByLabelText('Reporting currency'), 'in')
    await user.click(screen.getByRole('button', { name: 'Start research' }))
    expect(screen.getByText(/Enter a three-letter currency/)).toBeVisible()
    expect(start).not.toHaveBeenCalled()
    await user.type(screen.getByLabelText('Reporting currency'), 'r')
    await user.click(screen.getByRole('button', { name: 'Start research' }))
    await screen.findByRole('heading', { name: 'Clarify the request' })
    expect(start).toHaveBeenCalledExactlyOnceWith({
      role: 'Data Analyst', location: 'Bangalore, India', reporting_currency: 'INR',
      preferences: { seniority: 'Senior', work_arrangement: 'hybrid', required_skills: ['SQL', 'Tableau'] },
    })
  })

  it('opens a saved checkpoint by URL, submits two clarification rounds and approves on the same run', async () => {
    let state = makeRun('awaiting_clarification', clarification)
    const resumes: unknown[] = []
    transport((url, method, body) => {
      if (url.pathname === `/runs/${runId}/pending` && method === 'GET') return Response.json(state.pending)
      if (url.pathname === `/runs/${runId}` && method === 'GET') return Response.json(state)
      if (url.pathname === `/runs/${runId}/resume` && method === 'POST') {
        resumes.push(body)
        state = resumes.length === 1 ? makeRun('awaiting_clarification', followup)
          : resumes.length === 2 ? makeRun('awaiting_approval', approval)
            : makeRun('collection_complete', null, 'ready')
        return Response.json(state)
      }
      throw new Error(`Unexpected request ${method} ${url.pathname}`)
    })
    const user = userEvent.setup()
    app(`/research/${runId}`)
    const answer = await screen.findByRole('radio', { name: 'Mechanical Engineer' })
    await user.click(screen.getByRole('button', { name: 'Submit answers' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Answer this question')
    await user.click(answer)
    await user.click(screen.getByRole('button', { name: 'Submit answers' }))
    await user.type(await screen.findByRole('textbox', { name: 'What focus should we use?' }), 'Manufacturing')
    await user.click(screen.getByRole('button', { name: 'Submit answers' }))
    await screen.findByRole('heading', { name: 'Review the proposed search' })
    expect(resumes).toHaveLength(2)
    await user.click(screen.getByRole('button', { name: 'Edit plan' }))
    await user.clear(screen.getByLabelText('Target posting count'))
    await user.type(screen.getByLabelText('Target posting count'), '3')
    await user.click(screen.getByRole('button', { name: 'Approve edited plan' }))
    expect(await screen.findByRole('link', { name: 'Open market brief' })).toHaveAttribute('href', `/research/${runId}/report`)
    expect(resumes).toEqual([
      { interaction_id: 'checkpoint-discipline', reply: { type: 'clarification', answers: [{ question_id: 'discipline-id', answer: 'Mechanical Engineer' }] } },
      { interaction_id: 'checkpoint-focus', reply: { type: 'clarification', answers: [{ question_id: 'focus-id', answer: 'Manufacturing' }] } },
      { interaction_id: 'checkpoint-plan', reply: { type: 'plan_approval', decision: 'edit', edits: { target_posting_count: 3 } } },
    ])
  })

  it('shows a recoverable loading and error state without exposing server details', async () => {
    let complete: (response: Response) => void = () => undefined
    transport(() => new Promise<Response>((resolve) => { complete = resolve }))
    app(`/research/${runId}`)
    expect(screen.getByText('Loading research state…')).toBeVisible()
    complete(Response.json({ detail: 'Internal stack trace' }, { status: 404 }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Check the research ID')
    expect(screen.queryByText('Internal stack trace')).not.toBeInTheDocument()
  })

  it('reloads the current interaction after a stale approval without resubmitting', async () => {
    const mutations = vi.fn()
    let state = makeRun('awaiting_approval', approval)
    transport((url, method, body) => {
      if (url.pathname.endsWith('/pending')) return Response.json(state.pending)
      if (method === 'POST') {
        mutations(body)
        state = makeRun('cancelled')
        return Response.json({ detail: 'The interaction is no longer current.' }, { status: 409 })
      }
      return Response.json(state)
    })
    const user = userEvent.setup()
    app(`/research/${runId}`)
    await user.click(await screen.findByRole('button', { name: 'Approve search' }))
    expect(await screen.findByRole('heading', { name: 'Research cancelled' })).toBeVisible()
    expect(mutations).toHaveBeenCalledExactlyOnceWith({ interaction_id: 'checkpoint-plan', reply: { type: 'plan_approval', decision: 'approve' } })
  })
})

describe('saved report', () => {
  it('shows limited evidence, preserves the old brief during regeneration and opens previous versions', async () => {
    let version = 1
    let publish: (response: Response) => void = () => undefined
    const regeneration = vi.fn()
    transport((url, method, body) => {
      if (url.pathname.endsWith('/regenerate') && method === 'POST') {
        regeneration(body)
        return new Promise<Response>((resolve) => { publish = resolve })
      }
      if (url.pathname === `/runs/${runId}/report` && method === 'GET') return Response.json(makeReport(Number(url.searchParams.get('version') ?? version)))
      throw new Error(`Unexpected request ${method} ${url.pathname}`)
    })
    const user = userEvent.setup()
    app(`/research/${runId}/report`)
    expect(await screen.findByRole('heading', { name: 'Mechanical Engineer', level: 1 })).toBeVisible()
    expect(screen.getByText('Insufficient comparable salary evidence')).toBeVisible()
    expect(screen.getByText('Partial skill coverage')).toBeVisible()
    expect(screen.getByText(/Cumulative windows/)).toBeVisible()
    expect(screen.getByRole('link', { name: 'Download Markdown' })).toHaveAttribute('href', expect.stringContaining('format=markdown&download=true&version=1'))
    await user.click(screen.getByRole('button', { name: 'Regenerate' }))
    const dialog = screen.getByRole('dialog')
    await user.click(within(dialog).getByRole('checkbox'))
    await user.click(within(dialog).getByRole('button', { name: 'Regenerate report' }))
    expect(await screen.findByText(/This version remains available/)).toBeVisible()
    expect(screen.getByText('Ready · Version 1')).toBeVisible()
    expect(regeneration).toHaveBeenCalledExactlyOnceWith({ retry_failed_skills: false })
    version = 2
    publish(Response.json({ run_id: runId, report_status: 'ready', report_version: version }))
    expect(await screen.findByText('Ready · Version 2')).toBeVisible()
    await user.selectOptions(screen.getByLabelText('Report version'), '1')
    expect(await screen.findByText('Ready · Version 1')).toBeVisible()
    expect(screen.getByRole('link', { name: 'Download JSON' })).toHaveAttribute('href', expect.stringContaining('version=1'))
    await waitFor(() => expect(localStorage.getItem('scout.research.v1')).toContain('"version":2'))
  })

  it('keeps the published brief and download links after a regeneration conflict', async () => {
    const regeneration = vi.fn()
    transport((url, method, body) => {
      if (url.pathname.endsWith('/regenerate') && method === 'POST') {
        regeneration(body)
        return Response.json({ detail: 'Regeneration reduced skill coverage. The previous version is available.' }, { status: 409 })
      }
      return Response.json(makeReport(2))
    })
    const user = userEvent.setup()
    app(`/research/${runId}/report`)
    await user.click(await screen.findByRole('button', { name: 'Regenerate' }))
    await user.click(screen.getByRole('button', { name: 'Regenerate report' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('couldn’t publish a validated version')
    expect(screen.getByText('Ready · Version 2')).toBeVisible()
    expect(screen.getByRole('link', { name: 'Download JSON' })).toHaveAttribute('href', expect.stringContaining('version=2'))
    expect(regeneration).toHaveBeenCalledExactlyOnceWith({ retry_failed_skills: true })
  })
})
