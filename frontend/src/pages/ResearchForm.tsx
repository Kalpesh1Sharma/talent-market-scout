import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, ArrowUpRight, ChevronDown, MapPin } from 'lucide-react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useNavigate } from 'react-router'
import { ApiError, api, keys } from '../api/client'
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

export function ResearchForm() {
  const [role, setRole] = useState('')
  const [location, setLocation] = useState('')
  const [currency, setCurrency] = useState('')
  const [preferences, setPreferences] = useState(false)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const navigate = useNavigate()
  const cache = useQueryClient()
  const health = useHealth()
  const send = useSingleFlight()
  const publicDemo = health.data?.mode === 'public-demo'
  const savedOnly = publicDemo || health.data?.mode === 'read-only' || health.data?.mode === 'saved-reports'
  const mutation = useMutation({
    mutationFn: api.start,
    onSuccess: (run) => {
      rememberRun(run)
      cache.setQueryData(keys.run(run.thread_id), run)
      void navigate(`/research/${run.thread_id}`)
    },
  })

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (savedOnly || health.isPending) return
    const data = new FormData(event.currentTarget)
    const value = (key: string) => String(data.get(key) ?? '').trim() || undefined
    const fields: Record<string, string> = {}
    if (!role.trim()) fields.role = 'Enter a role to start your research.'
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

  if (publicDemo) return <div className="research-page history-page">
    <PageIntro kicker="Hiring intelligence" title="Scout" accent="demo" subtitle="Review the evidence, recommendations and methodology in a saved market brief." />
    <DemoReports />
  </div>

  return <div className="research-page">
    <div className="research-layout">
      <div className="research-work">
        <PageIntro kicker="Hiring intelligence" title="New" accent="research" subtitle="Set the role and location to build an evidence-backed market brief." />
        {savedOnly && <div className="page-notice"><Notice title="Saved reports are available">Research execution is disabled in this workspace. <Link className="inline-link" to="/reports">Open a saved report <ArrowUpRight size={14} /></Link></Notice></div>}
        <form className="research-form" onSubmit={submit} noValidate>
          <div className="form-heading">
            <h2>Define your search</h2>
          </div>
          <fieldset className="form-fields" disabled={mutation.isPending}>
            <div className="form-scope">
              <div className="field field-role">
                <label htmlFor="role">Role or job title <span className="required-mark" aria-hidden="true">*</span></label>
                <input id="role" name="role" placeholder="e.g. Data Analyst" required value={role} onChange={(event) => setRole(event.target.value)} {...fieldProps('role')} />
                {errorFor('role')}
              </div>
              <div className="field field-location">
                <label htmlFor="location">Location <span className="optional">Optional</span></label>
                <div className="input-icon"><MapPin size={17} aria-hidden="true" /><input id="location" name="location" placeholder="e.g. Bangalore, India" value={location} onChange={(event) => setLocation(event.target.value)} {...fieldProps('location')} /></div>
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
            <div className="preferences">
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
            </div>
          </fieldset>
          {mutation.error && <Notice danger>{mutation.error.message}</Notice>}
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
            <li><div><strong>Review the search</strong><span>Check the plan when approval is enabled.</span></div></li>
            <li><div><strong>Read the brief</strong><span>Review demand, pay and skills alongside the evidence.</span></div></li>
          </ol>
        </div>
      </aside>
    </div>
  </div>
}
