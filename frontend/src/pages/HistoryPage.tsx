import { ArrowRight } from 'lucide-react'
import { useId, useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useNavigate } from 'react-router'
import { useHealth } from '../api/health'
import { isPublicMode } from '../api/client'
import { SignalArt } from '../components/SignalArt'
import { Button, date, label, PageIntro } from '../components/ui'
import { isRunId, useHistory } from '../history'
import { DemoReports } from './DemoReports'

export function HistoryPage({ reportsOnly = false }: { reportsOnly?: boolean }) {
  const health = useHealth()
  const records = useHistory().filter((entry) => !reportsOnly || entry.version)
  const navigate = useNavigate()
  const fieldId = useId()
  const [runId, setRunId] = useState('')
  const [invalid, setInvalid] = useState(false)
  function open(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const id = runId.trim().toLowerCase()
    setInvalid(!isRunId(id))
    if (isRunId(id)) void navigate(`/research/${id}${reportsOnly ? '/report' : ''}`)
  }

  if (reportsOnly && isPublicMode(health.data?.mode)) {
    return <div className="history-page">
      <PageIntro title="Reports" subtitle="Explore the market briefs available in this public demonstration." />
      <DemoReports />
    </div>
  }

  return <div className="history-page">
    <PageIntro title={reportsOnly ? 'Reports' : 'Research history'}
      subtitle={reportsOnly ? 'Open and export market briefs you’ve viewed in this browser.' : 'Pick up where you left off or reopen a research run by ID.'} />
    <form className="surface open-run" onSubmit={open} noValidate>
      <div className="field">
        <label htmlFor={fieldId}>Open {reportsOnly ? 'a report' : 'research'} by ID</label>
        <input id={fieldId} className="mono" spellCheck={false} placeholder="Enter a research UUID" value={runId}
          onChange={(event) => { setRunId(event.target.value); setInvalid(false) }} aria-invalid={invalid} aria-describedby={invalid ? `${fieldId}-error` : undefined} />
        {invalid && <span className="field-error" id={`${fieldId}-error`}>Enter a valid research UUID.</span>}
      </div>
      <Button type="submit" end={<ArrowRight size={16} />}>Open {reportsOnly ? 'report' : 'run'}</Button>
    </form>
    <section className="surface saved-runs" aria-labelledby="saved-title">
      <div className="saved-heading"><h2 id="saved-title">{reportsOnly ? 'Recently viewed reports' : 'Recent research'}</h2><p className="muted">Saved in this browser. Another device can open the same research with its ID.</p></div>
      {records.length ? <ul>{records.map((entry) => <li key={entry.id}>
        <Link to={`/research/${entry.id}${reportsOnly ? '/report' : ''}`}>
          <span className="saved-name"><strong>{entry.role}</strong><small>{entry.location ?? 'Location to be confirmed'} · {date(entry.date)}</small></span>
          <span className="tag tag-neutral">{reportsOnly ? `Version ${entry.version}` : label(entry.status)}</span>
          <ArrowRight size={17} aria-hidden="true" />
        </Link>
      </li>)}</ul> : <div className="empty-state"><SignalArt variant="compact" /><h3>{reportsOnly ? 'No reports viewed yet' : 'No recent research'}</h3><p>Open an existing {reportsOnly ? 'brief' : 'run'} using its ID.</p>{!reportsOnly && <Link className="inline-link" to="/">Start new research <ArrowRight size={14} /></Link>}</div>}
    </section>
  </div>
}
