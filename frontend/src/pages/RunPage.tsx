import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, ClipboardCheck, FileText, RefreshCw } from 'lucide-react'
import { useEffect } from 'react'
import { Link, useParams } from 'react-router'
import { ApiError, api, keys, sandboxApi } from '../api/client'
import type { Resume, Run } from '../api/client'
import { Button, date, label, Loading, Notice, number, PageIntro, useSingleFlight } from '../components/ui'
import { isRunId, rememberReport, rememberRun } from '../history'
import { ApprovalForm, ClarificationForm, PlanDetails, RequestDetails } from './Interactions'
import { SandboxNotice } from './ResearchForm'

const waiting = (run?: Run) => run?.run.status === 'awaiting_clarification' || run?.run.status === 'awaiting_approval'

export function RunPage({ sandbox = false }: { sandbox?: boolean }) {
  const { runId = '' } = useParams()
  if (!isRunId(runId)) return <Notice danger title="Invalid research ID"><Link className="inline-link" to={sandbox ? '/sandbox' : '/history'}>{sandbox ? 'Open interactive demo' : 'Open Research history'}</Link></Notice>
  return <RunView key={`${sandbox}-${runId}`} id={runId} sandbox={sandbox} />
}

function RunView({ id, sandbox }: { id: string; sandbox: boolean }) {
  const cache = useQueryClient()
  const send = useSingleFlight()
  const client = sandbox ? sandboxApi : api
  const runKey = keys.run(id, sandbox)
  const home = sandbox ? '/sandbox?new=1' : '/'
  const reportPath = `${sandbox ? '/sandbox' : ''}/research/${id}/report`
  const status = useQuery({
    queryKey: runKey,
    queryFn: ({ signal }) => client.run(id, signal),
    staleTime: 0,
    refetchInterval: ({ state }) => !state.error && !waiting(state.data)
      && (state.data?.run.status === 'running' || state.data?.report_status === 'processing') ? 2_500 : false,
  })
  const run = status.data
  const pending = useQuery({
    queryKey: keys.pending(id, run?.pending?.interaction_id, sandbox),
    queryFn: ({ signal }) => client.pending(id, signal),
    enabled: waiting(run),
    staleTime: 0,
  })
  const readOnly = !sandbox && status.error instanceof ApiError && status.error.status === 503
  const savedReport = useQuery({
    queryKey: keys.report(id, undefined, sandbox),
    queryFn: ({ signal }) => client.report(id, undefined, signal),
    enabled: readOnly,
  })

  const resume = useMutation({
    mutationFn: (body: Resume) => client.resume(id, body),
    onSuccess: (next) => {
      cache.setQueryData(runKey, next)
      void cache.invalidateQueries({ queryKey: keys.report(id, undefined, sandbox) })
    },
    onError: async (error) => {
      if (error instanceof ApiError && (sandbox ? [0, 409, 410, 503] : [0, 409]).includes(error.status)) {
        await cache.invalidateQueries({ queryKey: runKey })
        await cache.invalidateQueries({ queryKey: keys.pending(id, undefined, sandbox).slice(0, 2) })
      }
    },
  })
  useEffect(() => { if (run && !sandbox) rememberRun(run) }, [run, sandbox])
  useEffect(() => { if (savedReport.data && !sandbox) rememberReport(savedReport.data) }, [savedReport.data, sandbox])

  if (readOnly && !run) {
    if (savedReport.isPending) return <Loading>Looking for a saved report…</Loading>
    if (savedReport.data) return <div className="run-page">
      <PageIntro title={savedReport.data.search_plan.primary_role ?? savedReport.data.recommended_title}
        subtitle="This run has a saved market brief." kicker="Saved research" />
      <Link className="button button-primary" to={`/research/${id}/report`}>Open market brief<ArrowRight size={17} /></Link>
    </div>
    return <Notice danger title="Research unavailable">{savedReport.error?.message ?? status.error?.message} <Link className="inline-link" to="/history">Return to Research history</Link>.</Notice>
  }
  if (sandbox && status.error instanceof ApiError && [404, 410].includes(status.error.status)) return <Notice danger title="Sandbox run unavailable">
    {status.error.message} <Link className="inline-link" to={home}>Open interactive demo</Link>
  </Notice>
  if (!run && status.isPending) return <Loading>Loading research state…</Loading>
  if (!run) return <Notice danger title="Research unavailable">{status.error?.message} <Button variant="quiet" onClick={() => void status.refetch()}>Retry</Button> <Link to={sandbox ? home : '/history'} className="inline-link">Open another run</Link></Notice>

  const request = run.resolved_request ?? run.request
  const phase = run.run.status
  const active = phase === 'running' || run.report_status === 'processing'
  const retained = run.collection?.retained ?? 0
  const interaction = pending.data && (!run.pending || pending.data.interaction_id === run.pending.interaction_id) ? pending.data.interaction : undefined
  const reply = (value: Resume['reply']) => {
    const current = pending.data
    if (!current || !interaction) return
    void send(() => resume.mutateAsync({ interaction_id: current.interaction_id, reply: value }).catch(() => undefined))
  }

  return <div className="run-page">
    <PageIntro kicker={sandbox ? 'Interactive sandbox' : 'Research run'} title={request.role} subtitle={request.location ?? 'Location to be confirmed'} />
    {sandbox && <SandboxNotice />}
    <div className="run-meta"><span className="tag tag-neutral">{label(phase)}</span><time dateTime={run.run.started_at}>{date(run.run.started_at)}</time><code>{id}</code></div>
    {status.isError && <Notice danger>{status.error.message} <Button variant="quiet" onClick={() => void status.refetch()}>Refresh state</Button></Notice>}
    {resume.isPending && <Loading>Scout is processing your response. Keep this tab open for the next step.</Loading>}
    {resume.error && <Notice danger title="Couldn’t submit the response">
      {resume.error instanceof ApiError && resume.error.status === 409 ? 'This checkpoint was updated or is already being processed. Review the current state before submitting again.' : resume.error.message}
    </Notice>}
    {waiting(run) ? <>
      {pending.isError && <Notice danger title="Checkpoint unavailable">{pending.error.message} <Button variant="quiet" onClick={() => { void status.refetch(); void pending.refetch() }}>Refresh state</Button></Notice>}
      {!pending.isError && !interaction && <Loading>Loading the current checkpoint…</Loading>}
      {!pending.isError && interaction?.type === 'clarification' &&
        <ClarificationForm key={pending.data?.interaction_id} interaction={interaction} busy={resume.isPending || status.isError} onReply={reply} allowOther={!sandbox} />}
      {!pending.isError && interaction?.type === 'plan_approval' && <>
        {run.planning_outcome === 'deterministic_fallback' && <Notice>Scout used the validated primary role to create this search plan.</Notice>}
        {run.planning_outcome === 'partial_variant_acceptance' && <Notice>Scout retained only title variants that passed scope validation.</Notice>}
        <ApprovalForm key={pending.data?.interaction_id} plan={interaction.plan} busy={resume.isPending || status.isError} onReply={reply} allowEdits={!sandbox} />
      </>}
    </> : <>
      <section className="surface checkpoint run-outcome">
        {active ? <>
          <h2>{run.report_status === 'processing' ? 'Analyzing retained postings' : 'Research in progress'}</h2>
          <p className="muted">This page will update when Scout reaches the next checkpoint or publishes results.</p>
          {!status.isError && <Loading>Waiting for the backend to update…</Loading>}
        </> : <RunOutcome run={run} home={home} reportPath={reportPath} retained={retained} onRefresh={() => void status.refetch()} />}
      </section>
      <details className="surface disclosure evidence-disclosure"><summary>Original request</summary><RequestDetails request={run.request} /></details>
      {run.active_plan && <details className="surface disclosure evidence-disclosure"><summary>Search plan</summary><PlanDetails plan={run.active_plan} /></details>}
    </>}
  </div>
}

function RunOutcome({ run, home, reportPath, retained, onRefresh }: { run: Run, home: string, reportPath: string, retained: number, onRefresh: () => void }) {
  const phase = run.run.status
  const unavailable = phase === 'insufficient_input' || phase === 'failed'
  const rateLimited = run.model_attempts?.some(({ outcome }) => outcome === 'rate_limited' || outcome === 'quota_exhausted')
    || run.search_attempts?.some(({ outcome }) => outcome.stop_reason === 'rate_limited')
  if (phase === 'cancelled') return <><h2>Research cancelled</h2><p>This search ended at the approval checkpoint.</p><Link className="inline-link" to={home}>Start new research <ArrowRight size={16} /></Link></>
  if (unavailable) {
    const unsupported = run.model_attempts?.some(({ diagnostics }) => diagnostics?.some(({ code }) => code === 'unsupported_market'))
    return <>
      <h2>{unsupported ? 'Supported location needed' : phase === 'insufficient_input' ? 'Research scope unresolved' : 'Research couldn’t finish'}</h2>
      <p>{unsupported ? 'Scout couldn’t resolve a market supported by the jobs provider. Confirm the city or region and country in a new request.' : phase === 'insufficient_input'
        ? 'Enter a specific role and search location in a new request.'
        : rateLimited ? 'A provider reached its rate or quota limit. Check provider capacity before starting another run.'
          : 'Scout couldn’t finish planning or collection. Review the scope before starting a new run.'}</p>
      <Link className="inline-link" to={home}>Start new research <ArrowRight size={16} /></Link>
    </>
  }
  if (run.report_status === 'no_evidence' || (!retained && phase === 'insufficient_evidence')) {
    return <><h2>No retained postings</h2><p>No postings matched the evidence criteria for this search. Consider a broader date range or title for a new request.</p><Link className="inline-link" to={home}>Start new research <ArrowRight size={16} /></Link></>
  }
  return <>
    <div className="section-icon"><ClipboardCheck size={21} aria-hidden="true" /></div>
    <h2>{run.report_status === 'ready' ? 'Market brief ready' : run.report_status === 'failed' ? 'Report generation failed' : 'Collection finished'}</h2>
    <p>{number(retained)} relevant postings retained.{phase === 'partial' || phase === 'insufficient_evidence' ? ' The collection has limited evidence.' : ''}</p>
    {rateLimited && <Notice>A provider reached its rate or quota limit during this run. Review the collection notes in the brief.</Notice>}
    {run.report_status === 'ready'
      ? <Link className="button button-primary" to={reportPath}><FileText size={17} />Open market brief<ArrowRight size={17} /></Link>
      : <div className="checkpoint-actions">
        <Button variant="secondary" onClick={onRefresh}><RefreshCw size={16} />Refresh report status</Button>
        <Link className="inline-link" to={reportPath}>Check for a saved brief<ArrowRight size={16} /></Link>
      </div>}
  </>
}
