import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, ArrowUpRight, ChevronDown, MapPin } from 'lucide-react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { ApiError, api, isPublicMode, keys, sandboxApi } from '../api/client'
import type { HiringRequest } from '../api/client'
import { useHealth } from '../api/health'
import { SignalArt } from '../components/SignalArt'
import { Button, Loading, Notice, PageIntro, useSingleFlight } from '../components/ui'
import { rememberRun } from '../history'
import { DemoReports } from './DemoReports'

const examples = [
  { role: 'Data Analyst', location: 'Bangalore, India', short: 'Bangalore' },
  { role: 'Engineer', location: 'Texas, USA', short: 'Texas' },
]

function PublicLanding() {
  return <div className="research-page">
    <div className="research-layout public-entry">
      <div className="research-work">
        <PageIntro kicker="Hiring intelligence" title="Scout" accent="demo"
          subtitle="Follow a hiring request from the first search plan to a brief on demand, compensation and skills." />
        <div className="public-entry-paths">
          <section>
            <h2>Run a guided search</h2>
            <p>Choose one of two scenarios, review a proposed plan and generate a brief from fictional postings.</p>
            <Link className="button button-primary" to="/sandbox">Try interactive demo<ArrowRight size={17} /></Link>
          </section>
          <section>
            <h2>Read a finished brief</h2>
            <p>Browse the synthetic catalogue and download saved editions in JSON or Markdown.</p>
            <Link className="button button-secondary" to="/reports">Explore saved market briefs<ArrowUpRight size={17} /></Link>
          </section>
        </div>
        <a className="inline-link" href={api.publicContract}>Inspect the public API contract <ArrowUpRight size={14} /></a>
      </div>
      <aside className="field-guide" aria-label="Sandbox information">
        <SignalArt />
        <div className="guide-content"><SandboxNotice /></div>
      </aside>
    </div>
  </div>
}

export function SandboxNotice({ restart = false }: { restart?: boolean }) {
  return <Notice title="Interactive sandbox">
    Synthetic evidence · No live provider calls · Temporary session
    {restart && <> · <Link className="inline-link" to="/sandbox?new=1">Try another scenario<ArrowRight size={14} /></Link></>}
  </Notice>
}

export function ResearchForm({ sandbox = false }: { sandbox?: boolean }) {
  const [role, setRole] = useState('')
  const [location, setLocation] = useState('')
  const [currency, setCurrency] = useState('')
  const [preferences, setPreferences] = useState(false)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const cache = useQueryClient()
  const health = useHealth()
  const send = useSingleFlight()
  const publicDemo = health.data?.mode === 'public-demo'
  const sandboxEnabled = health.data?.mode === 'public-sandbox'
  const savedOnly = sandbox ? !sandboxEnabled : isPublicMode(health.data?.mode) || health.data?.mode === 'read-only' || health.data?.mode === 'saved-reports'
  const mutation = useMutation({
    mutationFn: async (body: HiringRequest) => {
      if (!sandbox) return api.start(body)
      const reset = params.get('new') === '1'
      await sandboxApi.session(reset)
      if (reset) {
        cache.removeQueries({ predicate: (query) => String(query.queryKey[0]).startsWith('sandbox-') })
        setParams({}, { replace: true })
      }
      return sandboxApi.start(body.role, body.location ?? '')
    },
    onSuccess: (run) => {
      if (!sandbox) rememberRun(run)
      cache.setQueryData(keys.run(run.thread_id, sandbox), run)
      void navigate(`${sandbox ? '/sandbox' : ''}/research/${run.thread_id}`)
    },
  })

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (savedOnly || health.isPending) return
    const data = new FormData(event.currentTarget)
    const value = (key: string) => String(data.get(key) ?? '').trim() || undefined
    const fields: Record<string, string> = {}
    if (!role.trim()) fields.role = 'Enter a role to start your research.'
    if (sandbox && !location.trim()) fields.location = 'Enter the location or choose a scenario below.'
    if (currency.trim() && !/^[A-Za-z]{3}$/.test(currency.trim())) {
      fields.reporting_currency = 'Enter a three-letter currency code, such as INR or USD.'
      setPreferences(true)
    }
    setErrors(fields)
    if (Object.keys(fields).length) return
    const workArrangement = value('work_arrangement')
    const body: HiringRequest = {
      role: role.trim(),
      location: location.trim() || undefined,
      reporting_currency: currency.trim().toUpperCase() || undefined,
      preferences: {
        seniority: value('seniority'),
        work_arrangement: workArrangement === 'remote' || workArrangement === 'hybrid' || workArrangement === 'on_site' ? workArrangement : undefined,
        employment_type: value('employment_type'),
        required_skills: [...new Set(value('required_skills')?.split(/[,\n]/).map((skill) => skill.trim()).filter(Boolean))],
        notes: value('notes'),
      },
    }
    void send(async () => {
      try { await mutation.mutateAsync(body) } catch (error) {
        if (error instanceof ApiError && error.fields.length) {
          setErrors(Object.fromEntries(error.fields.map((key) => [key.split('.').slice(0, key.startsWith('preferences.') ? 2 : 1).join('.'), 'Review this field.'])))
          if (error.fields.some((key) => key.startsWith('preferences.') || key === 'reporting_currency')) setPreferences(true)
        }
      }
    })
  }

  const errorFor = (name: string) => errors[name] && <span className="field-error" id={`error-${name}`}>{errors[name]}</span>
  const fieldProps = (name: string) => ({ 'aria-invalid': Boolean(errors[name]), 'aria-describedby': errors[name] ? `error-${name}` : undefined })

  if (!sandbox && sandboxEnabled) return <PublicLanding />
  if (!sandbox && publicDemo) return <div className="research-page history-page">
    <PageIntro kicker="Hiring intelligence" title="Scout" accent="demo" subtitle="Review the evidence, recommendations and methodology in a saved market brief." />
    <DemoReports />
  </div>
  if (sandbox && health.isPending) return <Loading>Checking sandbox availability…</Loading>
  if (sandbox && !sandboxEnabled) return <Notice title="Interactive sandbox unavailable">
    <Link className="inline-link" to="/reports">Explore saved market briefs</Link>{health.isError && <> or <Button variant="quiet" onClick={() => void health.refetch()}>Retry</Button></>}
  </Notice>

  return <div className="research-page">
    <div className="research-layout">
      <div className="research-work">
        <PageIntro kicker={sandbox ? 'Interactive sandbox' : 'Hiring intelligence'} title="New" accent="research"
          subtitle={sandbox ? 'Choose Data Analyst in Bangalore or Engineer in Texas. The sandbox has fictional evidence for these two scenarios.' : 'Set the role and location to build an evidence-backed market brief.'} />
        {sandbox && <div className="page-notice"><SandboxNotice /></div>}
        {savedOnly && <div className="page-notice"><Notice title="Saved reports are available">Research execution is disabled in this workspace. <Link className="inline-link" to="/reports">Open a saved report <ArrowUpRight size={14} /></Link></Notice></div>}
        <form className="research-form" onSubmit={submit} noValidate>
          <div className="form-heading">
            <h2>Define your search</h2>
          </div>
          <fieldset className="form-fields" disabled={mutation.isPending}>
            <div className="form-scope">
              <div className="field field-role">
                <label htmlFor="role">Role or job title <span className="required-mark" aria-hidden="true">*</span></label>
                <input id="role" name="role" placeholder="e.g. Data Analyst" required maxLength={sandbox ? 80 : undefined} value={role} onChange={(event) => setRole(event.target.value)} {...fieldProps('role')} />
                {errorFor('role')}
              </div>
              <div className="field field-location">
                <label htmlFor="location">Location {sandbox ? <span className="required-mark" aria-hidden="true">*</span> : <span className="optional">Optional</span>}</label>
                <div className="input-icon"><MapPin size={17} aria-hidden="true" /><input id="location" name="location" placeholder="e.g. Bangalore, India" value={location} required={sandbox} maxLength={sandbox ? 100 : undefined} onChange={(event) => setLocation(event.target.value)} {...fieldProps('location')} /></div>
                {errorFor('location')}
              </div>
            </div>
            <div className="examples"><span>Try an example</span>
              {examples.map((example) => <Button variant="secondary" key={example.role} className="example-button"
                data-selected={role === example.role && location === example.location ? '' : undefined} onClick={() => {
                setRole(example.role)
                setLocation(example.location)
                setErrors({})
              }}>{example.role} · {example.short}<ArrowUpRight size={13} aria-hidden="true" /></Button>)}
            </div>
            {!sandbox && <div className="preferences">
              <button type="button" className="preferences-toggle" aria-expanded={preferences} aria-controls="preferences-fields" onClick={() => setPreferences(!preferences)}>
                <span>Search preferences <small>Optional</small></span>
                <ChevronDown size={17} className={preferences ? 'rotate-180' : ''} aria-hidden="true" />
              </button>
              <div id="preferences-fields" className="preferences-fields" hidden={!preferences}>
                <div className="field"><label htmlFor="seniority">Seniority</label><input id="seniority" name="seniority" placeholder="e.g. Senior" {...fieldProps('preferences.seniority')} />{errorFor('preferences.seniority')}</div>
                <div className="field"><label htmlFor="work">Work arrangement</label><select id="work" name="work_arrangement" {...fieldProps('preferences.work_arrangement')}><option value="">Any arrangement</option><option value="remote">Remote</option><option value="hybrid">Hybrid</option><option value="on_site">On-site</option></select>{errorFor('preferences.work_arrangement')}</div>
                <div className="field"><label htmlFor="employment">Employment type</label><input id="employment" name="employment_type" placeholder="e.g. Full-time" {...fieldProps('preferences.employment_type')} />{errorFor('preferences.employment_type')}</div>
                <div className="field"><label htmlFor="currency">Reporting currency</label><input id="currency" name="reporting_currency" placeholder="e.g. INR" value={currency} onChange={(event) => setCurrency(event.target.value)} {...fieldProps('reporting_currency')} />{errorFor('reporting_currency')}</div>
                <div className="field span-full"><label htmlFor="skills">Required skills</label><input id="skills" name="required_skills" placeholder="e.g. SQL, Tableau" {...fieldProps('preferences.required_skills')} /><small className="muted">Separate skills with commas.</small>{errorFor('preferences.required_skills')}</div>
                <div className="field span-full"><label htmlFor="notes">Additional notes</label><textarea id="notes" name="notes" rows={3} placeholder="Any other hiring criteria" {...fieldProps('preferences.notes')} />{errorFor('preferences.notes')}</div>
              </div>
            </div>}
          </fieldset>
          {mutation.error && <Notice danger>{mutation.error.message}
            {sandbox && mutation.error instanceof ApiError && mutation.error.status === 409 && <> <Link className="inline-link" to="/sandbox?new=1" onClick={() => mutation.reset()}>Start a new demo</Link></>}
          </Notice>}
          <div className="form-footer">
            {mutation.isPending && <Loading>Scout is processing your request. Keep this tab open for the next step.</Loading>}
            <Button type="submit" end={<ArrowRight size={18} />} disabled={mutation.isPending || health.isPending || savedOnly}>{mutation.isPending ? 'Starting research…' : 'Start research'}</Button>
          </div>
        </form>
      </div>
      <aside className="field-guide" aria-label="Research process">
        <SignalArt />
        <div className="guide-content">
          <h2>How research works</h2>
          <ol role="list">
            <li><div><strong>Refine the scope</strong><span>Scout may ask about the role or location.</span></div></li>
            <li><div><strong>Review the search</strong><span>{sandbox ? 'Approve or cancel the search plan.' : 'Check the plan when approval is enabled.'}</span></div></li>
            <li><div><strong>Read the brief</strong><span>Review demand, pay and skills alongside the evidence.</span></div></li>
          </ol>
        </div>
      </aside>
    </div>
  </div>
}
