import type { components, paths } from './schema'

type Schemas = components['schemas']
export type HiringRequest = Schemas['HiringRequest']
export type Run = Schemas['RunResponse']
export type Pending = Schemas['PendingResponse']
export type Resume = Schemas['ResumeRequest']
export type SearchPlan = Schemas['SearchPlan']
export type MarketReport = Schemas['MarketReport']
export type DemoReport = Schemas['DemoReportSummary']
export type Analysis = Schemas['AnalysisResponse']
export type ReportStatus = Schemas['ReportStatus']
type HealthMode = paths['/health']['get']['responses'][200]['headers']['X-Scout-Mode']
export type Health = Schemas['HealthResponse'] & { mode?: HealthMode }
export const isPublicMode = (mode?: HealthMode) => mode === 'public-demo' || mode === 'public-sandbox'

const base = (import.meta.env.VITE_API_BASE_URL ?? (import.meta.env.DEV ? '/api' : '')).replace(/\/$/, '')
const runPath = (id: string, sandbox = false) => `${sandbox ? '/sandbox' : ''}/runs/${encodeURIComponent(id)}`
const reportPath = (id: string, sandbox = false) => `${runPath(id, sandbox)}/report`
const messages = new Map([
  ['This run is awaiting clarification.', 'Answer the outstanding questions to continue this research.'],
  ['This run is awaiting plan approval.', 'Review and approve the search plan before collection can begin.'],
  ['This run has no retained posting evidence for a report.', 'There are no retained postings to support a report.'],
  ['This run was cancelled.', 'This research was cancelled.'],
  ['Market report validation failed.', 'Scout could not validate a report for this run.'],
  ['The proposed edits violate the scope or search limits.', 'The edits exceed the search limits or change the approved scope. Review your titles, dates and posting target.'],
])

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public fields: string[] = [],
    public processing = false,
  ) {
    super(message)
  }
}

async function responseError(response: Response, sandbox: boolean) {
  const body = await response.json().catch(() => null) as { detail?: unknown } | null
  const detail = body?.detail
  const fields = Array.isArray(detail)
    ? detail.flatMap((item) => Array.isArray(item?.loc) ? [item.loc.slice(1).join('.')] : [])
    : []
  const known = typeof detail === 'string' ? messages.get(detail) ?? (sandbox ? detail : undefined) : undefined
  const processing = detail === 'Market analysis is still processing.' || detail === 'Collection is still processing.'
  const fallback: Record<number, string> = {
    403: 'This Scout installation is read-only. You can open and export saved reports.',
    404: 'We couldn’t find that run or report version. Check the research ID and version.',
    409: processing ? 'Scout is still processing this research.' : 'The research state has changed or no report is available. Refresh the latest state before continuing.',
    422: 'Scout couldn’t accept these inputs. Check the highlighted fields and try again.',
    429: 'The request limit was reached. Wait before trying again.',
    503: 'This workspace can display saved reports. Starting or resuming research requires an enabled, configured backend.',
  }
  return new ApiError(response.status, known ?? fallback[response.status] ?? 'Scout couldn’t complete the request. Try refreshing the page.', fields, processing)
}

async function request<T>(path: string, signal?: AbortSignal, body?: object): Promise<T> {
  const sandbox = path.startsWith('/sandbox/')
  const timeout = AbortSignal.timeout(body && !sandbox ? 900_000 : 20_000)
  try {
    const response = await fetch(`${base}${path}`, {
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      ...(body && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
    })
    if (!response.ok) throw await responseError(response, sandbox)
    const result = await response.json() as T
    if (path === '/health') {
      const mode = response.headers.get('X-Scout-Mode')
      return { ...result, mode: mode === 'public-sandbox' || mode === 'public-demo' || mode === 'read-only' || mode === 'research' || mode === 'saved-reports' ? mode : undefined }
    }
    return result
  } catch (error) {
    if (error instanceof ApiError || signal?.aborted) throw error
    if (timeout.aborted) {
      const message = body
        ? 'The request timed out. Scout may still be processing it. Check the research state before repeating the action.'
        : 'Scout took too long to respond. Try refreshing.'
      throw new ApiError(0, path === '/runs' && body
        ? 'The request timed out before Scout returned a research ID. The backend may still be working. Check with your workspace operator before starting another run.'
        : message)
    }
    throw new ApiError(0, 'Couldn’t reach the Scout backend. Check that the service is running and try again.')
  }
}

function runApi(sandbox: boolean) {
  return {
    run: (id: string, signal?: AbortSignal) => request<Run>(runPath(id, sandbox), signal),
    pending: (id: string, signal?: AbortSignal) => request<Pending>(`${runPath(id, sandbox)}/pending`, signal),
    resume: (id: string, body: Resume) => request<Run>(`${runPath(id, sandbox)}/resume`, undefined, body),
    report: (id: string, version: number | undefined, signal?: AbortSignal) =>
      request<MarketReport>(`${reportPath(id, sandbox)}${version ? `?version=${version}` : ''}`, signal),
    download: (id: string, version: number, format: 'json' | 'markdown') =>
      `${base}${reportPath(id, sandbox)}?format=${format}&download=true&version=${version}`,
  }
}

export const api = {
  ...runApi(false),
  health: (signal?: AbortSignal) => request<Health>('/health', signal),
  demoReports: (signal?: AbortSignal) => request<DemoReport[]>('/demo/reports', signal),
  publicContract: `${base}/api-contract`,
  start: (body: HiringRequest) => request<Run>('/runs', undefined, body),
  analysis: (id: string, signal?: AbortSignal) => request<Analysis>(`/runs/${encodeURIComponent(id)}/analysis`, signal),
  regenerate: (id: string, retryFailedSkills: boolean) =>
    request<Analysis>(`${reportPath(id)}/regenerate`, undefined, { retry_failed_skills: retryFailedSkills }),
}

export const sandboxApi = {
  ...runApi(true),
  session: (reset: boolean) => request<{ run_id: string | null; expires_in_seconds: number }>('/sandbox/session', undefined, { reset }),
  start: (role: string, location: string) => request<Run>('/sandbox/runs', undefined, { role, location }),
}

export const keys = {
  health: ['health'] as const,
  demoReports: ['demo-reports'] as const,
  run: (id: string, sandbox = false) => [sandbox ? 'sandbox-run' : 'run', id] as const,
  pending: (id: string, interactionId?: string, sandbox = false) => [sandbox ? 'sandbox-pending' : 'pending', id, interactionId] as const,
  analysis: (id: string) => ['analysis', id] as const,
  report: (id: string, version?: number, sandbox = false) => [sandbox ? 'sandbox-report' : 'report', id, version ?? 'latest'] as const,
}
