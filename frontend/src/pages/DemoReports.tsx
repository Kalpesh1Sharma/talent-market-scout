import { useQuery } from '@tanstack/react-query'
import { ArrowRight } from 'lucide-react'
import { Link } from 'react-router'
import { api, keys } from '../api/client'
import { SignalArt } from '../components/SignalArt'
import { Button, date, Loading, Notice } from '../components/ui'

export function useDemoReports(enabled = true) {
  return useQuery({
    queryKey: keys.demoReports,
    queryFn: ({ signal }) => api.demoReports(signal),
    enabled,
  })
}

export function DemoReports() {
  const catalog = useDemoReports()
  return <section className="surface saved-runs" aria-labelledby="demo-reports-title">
    <div className="saved-heading">
      <h2 id="demo-reports-title">Saved demonstration reports</h2>
      <p className="muted">These briefs were prepared in advance. Research execution is disabled in this workspace.</p>
      <a className="inline-link" href={api.publicContract}>Inspect the public API contract <ArrowRight size={14} aria-hidden="true" /></a>
    </div>
    {catalog.isPending ? <Loading>Loading demonstration reports…</Loading> :
      catalog.isError ? <Notice danger>The demonstration catalogue could not be loaded.{' '}
        <Button variant="secondary" onClick={() => void catalog.refetch()}>Retry</Button>
      </Notice> : catalog.data.length ? <ul>{catalog.data.map((report) => <li key={report.run_id}>
        <Link to={`/research/${report.run_id}/report`}>
          <span className="saved-name">
            <strong>{report.role}</strong>
            <small>{report.location} · {date(report.generated_at)}{report.contains_mock_evidence && ' · Synthetic demonstration'}</small>
          </span>
          <span className="tag tag-neutral">Version {report.versions[0]}</span>
          <ArrowRight size={17} aria-hidden="true" />
        </Link>
      </li>)}</ul> : <div className="empty-state">
        <SignalArt variant="compact" />
        <h3>No demonstration reports are available</h3>
        <p className="muted">When the operator installs approved reports, they’ll appear here with their available versions.</p>
      </div>}
  </section>
}
