import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, Download, MapPin, RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, useLocation, useParams, useSearchParams } from 'react-router'
import { ApiError, api, isPublicMode, keys, sandboxApi } from '../api/client'
import type { MarketReport } from '../api/client'
import { useHealth } from '../api/health'
import { SignalArt } from '../components/SignalArt'
import { Button, date, label, Loading, Modal, Notice, useSingleFlight } from '../components/ui'
import { isRunId, rememberReport } from '../history'
import { geography } from './Interactions'
import { Compensation, Demand, Evidence, Overview, Recommendations, Skills } from './ReportSections'
import { useDemoReports } from './DemoReports'
import { SandboxNotice } from './ResearchForm'

const sections = [
  ['overview', 'Overview'], ['demand', 'Hiring demand'], ['compensation', 'Compensation'],
  ['skills', 'Skills'], ['recommendations', 'Recommendations'], ['evidence', 'Evidence'],
]

export function ReportPage({ sandbox = false }: { sandbox?: boolean }) {
  const { runId = '' } = useParams()
  if (!isRunId(runId)) return <Notice danger title="Invalid research ID">Enter a research UUID in <Link className="inline-link" to="/reports">Reports</Link>.</Notice>
  return <ReportView key={`${sandbox}-${runId}`} id={runId} sandbox={sandbox} />
}

function ReportView({ id, sandbox }: { id: string; sandbox: boolean }) {
  const health = useHealth()
  const publicDemo = isPublicMode(health.data?.mode)
  const catalog = useDemoReports(publicDemo && !sandbox)
  const client = sandbox ? sandboxApi : api
  const runPath = `${sandbox ? '/sandbox' : ''}/research/${id}`
  const [params, setParams] = useSearchParams()
  const { hash } = useLocation()
  const versionParam = params.get('version')
  const version = versionParam === null ? undefined : Number(versionParam)
  const validVersion = version === undefined || (Number.isSafeInteger(version) && version > 0 && /^\d+$/.test(versionParam ?? ''))
  const latest = useQuery({
    queryKey: keys.report(id, undefined, sandbox),
    queryFn: ({ signal }) => client.report(id, undefined, signal),
    ...(sandbox && { staleTime: 0, gcTime: 0, refetchOnWindowFocus: true }),
    refetchInterval: ({ state }) => state.error instanceof ApiError && state.error.processing ? 3_000 : false,
  })
  const historical = useQuery({
    queryKey: keys.report(id, version, sandbox),
    queryFn: ({ signal }) => client.report(id, version, signal),
    ...(sandbox && { staleTime: 0, gcTime: 0, refetchOnWindowFocus: true }),
    enabled: validVersion && version !== undefined,
  })
  const requested = version === undefined ? latest : historical
  const report = requested.data
  useEffect(() => {
    if (report && !sandbox) rememberReport(report)
    if (report && hash) document.getElementById(hash.slice(1))?.scrollIntoView()
  }, [report, hash, sandbox])

  if (!validVersion) return <Notice danger title="Invalid report version">Choose a positive version number or <Link className="inline-link" to={`${runPath}/report`}>open the latest report</Link>.</Notice>
  if (requested.isPending) return <Loading>Loading the market brief…</Loading>
  if (sandbox && requested.error instanceof ApiError && (requested.error.status === 410 || (requested.error.status === 404 && version === undefined))) return <Notice danger title="Sandbox session unavailable">
    {requested.error.message} <Link className="inline-link" to="/sandbox?new=1">Open interactive demo</Link>
  </Notice>
  if (!report && requested.error instanceof ApiError && requested.error.processing) return <div className="report-unavailable">
    <Loading>Scout is still processing this research.</Loading><Link className="inline-link" to={runPath}>Open research status<ArrowRight size={16} /></Link>
  </div>
  if (!report) return <div className="report-unavailable">
    <Notice danger title="Market brief unavailable">{requested.error?.message}</Notice>
    <Button variant="secondary" onClick={() => void requested.refetch()}><RefreshCw size={16} />Refresh</Button>
    <Link className="inline-link" to={version ? `${runPath}/report` : runPath}>{version ? 'Open latest version' : 'Open research run'}<ArrowRight size={16} /></Link>
    <Link className="inline-link" to="/reports">Open another report<ArrowRight size={16} /></Link>
  </div>
  const newest = Math.max(latest.data?.version ?? 1, report.version)
  const versions = publicDemo || health.isPending
    ? catalog.data?.find((item) => item.run_id === report.run_id)?.versions ?? [report.version]
    : Array.from({ length: newest }, (_, index) => newest - index)
  const changeVersion = (next?: number) => setParams(next === undefined ? {} : { version: String(next) })

  return <article className="market-report">
    <ReportHeader report={report} latest={newest} versions={versions} version={version} onVersion={changeVersion} sandbox={sandbox} />
    {sandbox ? <SandboxNotice restart /> : report.analysis.quality.provenance.mock > 0 ? <Notice title="Synthetic demonstration">
      This brief contains fictional evidence and is for demonstration only.
    </Notice> : publicDemo && <Notice title="Saved demonstration report">This brief was prepared in advance.</Notice>}
    {requested.isError && <Notice danger>{requested.error.message} The last loaded version is still displayed.</Notice>}
    <nav className="report-nav" aria-label="Report sections">
      {sections.map(([anchor, name]) => <a aria-current={hash === `#${anchor}` ? 'location' : undefined} key={anchor} href={`#${anchor}`}>{name}</a>)}
    </nav>
    <Overview report={report} />
    <Demand demand={report.analysis.demand} />
    <Compensation report={report} />
    <Skills report={report} />
    <Recommendations report={report} />
    <Evidence report={report} />
  </article>
}

function ReportHeader({ report, latest, versions, version, onVersion, sandbox }: {
  report: MarketReport
  latest: number
  versions: number[]
  version?: number
  onVersion: (version?: number) => void
  sandbox: boolean
}) {
  const client = sandbox ? sandboxApi : api
  const plan = report.search_plan
  const notes = report.run_notes
  const resolved = notes.resolved_request
  const original = notes.original_request
  const role = resolved?.role ?? plan.primary_role ?? original.role
  const location = geography(plan.location)
  const different = role !== original.role
    || (location !== original.location && resolved?.location !== original.location)
  const live = report.analysis.quality.provenance.live ?? 0
  const cached = report.analysis.quality.provenance.cached ?? 0
  const mocked = report.analysis.quality.provenance.mock ?? 0
  const synthetic = mocked > 0 && live === 0 && cached === 0
  const quality = report.analysis.quality
  const limited = report.analysis.partial || quality.collection_sufficient === false || quality.provider_failure
  return <>
    <header className="report-cover">
      <div className="cover-copy">
        <div className="cover-top"><p className="eyebrow">{synthetic ? 'Synthetic demonstration' : 'Market brief'}</p><span className="cover-tag">Ready · Version {report.version}</span></div>
        <h1>{role}</h1>
        <p className="cover-location"><MapPin size={18} aria-hidden="true" />{location}</p>
        <div className="cover-bottom">
          <div><span>Search period</span><strong>{date(plan.date_range.start)} – {date(plan.date_range.end)}</strong></div>
          <div><span>Research reference</span><strong>{date(quality.reference_at)}</strong></div>
          <div><span>Report generated</span><strong>{date(report.generated_at)}</strong></div>
        </div>
      </div>
      <div className="cover-art"><SignalArt variant="brief" /></div>
    </header>
    <div className="report-controls">
      <div className="report-context">
        <span className={`tag ${limited ? 'tag-attention' : 'tag-neutral'}`}>{limited ? 'Limited evidence' : `${label(quality.demand_confidence ?? 'low')} demand confidence`}</span>
        <span className="small muted">{live} live · {cached} cached · {mocked} mock</span>
        {different && <span className="small muted">Originally requested {original.role}{original.location ? ` · ${original.location}` : ''}</span>}
      </div>
      <div className="export-controls">
        {!sandbox && <div className="edition-picker">
          <label htmlFor="report-version">Report version</label>
          <select id="report-version" value={version ?? 'latest'} onChange={(event) => onVersion(event.target.value === 'latest' ? undefined : Number(event.target.value))}>
            <option value="latest">Latest · V{latest}</option>
            {versions.map((item) => <option key={item} value={item}>Version {item}</option>)}
          </select>
        </div>}
        <div className="download-links">
          <a className="button button-secondary" href={client.download(report.run_id, report.version, 'json')} aria-label="Download JSON">JSON<Download size={15} aria-hidden="true" /></a>
          <a className="button button-secondary" href={client.download(report.run_id, report.version, 'markdown')} aria-label="Download Markdown">Markdown<Download size={15} aria-hidden="true" /></a>
        </div>
        {!sandbox && <Regenerate id={report.run_id} hasFailed={!!report.analysis.skills.failed_batches?.length}
          onLatest={() => onVersion()} />}
      </div>
    </div>
  </>
}

function Regenerate({ id, hasFailed, onLatest }: { id: string, hasFailed: boolean, onLatest: () => void }) {
  const [open, setOpen] = useState(false)
  const [retryFailed, setRetryFailed] = useState(true)
  const health = useHealth()
  const cache = useQueryClient()
  const send = useSingleFlight()
  const mutationKey = ['regenerate', id]
  const busy = useIsMutating({ mutationKey, exact: true }) > 0
  const regenerate = useMutation({
    mutationKey,
    mutationFn: () => api.regenerate(id, retryFailed),
    onSuccess: (result) => {
      if (result.report_status === 'ready') {
        void cache.invalidateQueries({ queryKey: keys.report(id) })
        void cache.invalidateQueries({ queryKey: keys.analysis(id) })
      }
    },
    onError: () => { void cache.invalidateQueries({ queryKey: keys.report(id) }) },
  })
  const invalid = regenerate.data && regenerate.data.report_status !== 'ready'
  const failure = regenerate.error instanceof ApiError && regenerate.error.status === 409
    ? 'Regeneration is already in progress or couldn’t publish a validated version. Refresh the report to check the latest version.'
    : regenerate.error?.message ?? (invalid ? 'Scout did not publish a new report. The previous version is still available.' : undefined)
  const published = regenerate.data?.report_status === 'ready' ? regenerate.data.report_version : undefined
  if (health.isPending || health.data?.mode === 'read-only' || isPublicMode(health.data?.mode)) return null

  return <>
    <Modal open={open} onOpenChange={setOpen} title="Regenerate report"
      description="Scout rebuilds the latest published brief from retained postings without making another job search. Configured analysis models may be used."
      trigger={<Button variant="secondary" disabled={busy}><RefreshCw size={16} aria-hidden="true" />Regenerate</Button>}>
      <label className="radio-option regeneration-option"><input type="checkbox" checked={retryFailed} onChange={(event) => setRetryFailed(event.target.checked)} />
        <span>Reuse successful extraction and retry failed skills<small>{hasFailed ? 'Scout can retry the failed skill batches in this report.' : 'Clear this option to recompute skill extraction from the saved postings.'}</small></span>
      </label>
      <div className="checkpoint-actions">
        <Button disabled={busy} onClick={() => {
          setOpen(false)
          void send(() => regenerate.mutateAsync().catch(() => undefined))
        }}>Regenerate report<ArrowRight size={17} aria-hidden="true" /></Button>
        <Button variant="quiet" onClick={() => setOpen(false)}>Cancel</Button>
      </div>
    </Modal>
    {busy && <div className="export-feedback"><Loading>Regenerating the brief. This version remains available.</Loading></div>}
    {failure && <div className="export-feedback"><Notice danger>{failure}</Notice></div>}
    {published && <div className="export-feedback"><Notice>Version {published} published. <button type="button" className="text-button" onClick={onLatest}>View latest</button></Notice></div>}
  </>
}
