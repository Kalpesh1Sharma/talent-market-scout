import type { ReactNode } from 'react'
import type { MarketReport } from '../api/client'
import { date, label, Notice, number, percent } from '../components/ui'
import { geography, PlanDetails, RequestDetails } from './Interactions'

type Analysis = MarketReport['analysis']
type Skill = NonNullable<Analysis['skills']['frequencies']>[number]
type Count = { label: string; count: number }

function Section({ id, title, description, children }: {
  id: string
  title: string
  description?: string
  children: ReactNode
}) {
  return <section className="report-section" id={id} aria-labelledby={`${id}-heading`}>
    <div className="report-section-heading"><div>
      <h2 id={`${id}-heading`}>{title}</h2>{description && <p className="muted">{description}</p>}
    </div></div>
    {children}
  </section>
}

function Metric({ value, name, detail, color }: { value: string, name: string, detail: string, color: string }) {
  return <div className={`report-metric metric-${color}`}><dt>{name}</dt><dd><strong>{value}</strong><span>{detail}</span></dd></div>
}

export function Overview({ report }: { report: MarketReport }) {
  const { demand, compensation, skills, partial } = report.analysis
  return <section className="report-section overview-section" id="overview" aria-labelledby="overview-heading">
    <div className="overview-spread">
      <div className="executive-summary">
        <h2 id="overview-heading">Executive <em>overview</em></h2>
        <div>{report.executive_summary.map((summary, index) => <p key={index}>{summary}</p>)}</div>
      </div>
      <dl className="report-metrics">
        <Metric color="lead" value={number(demand.unique_postings)} name="Relevant postings" detail="Unique postings analyzed" />
        <Metric color="apricot" value={number(demand.distinct_employers)} name="Distinct listed employers" detail={`Named in ${number(demand.known_employer_postings)} postings`} />
        <Metric color="coral" value={compensation.disclosure_rate == null ? '—' : percent(compensation.disclosure_rate)}
          name="Salary disclosure" detail={`${number(compensation.disclosed_count)} of ${number(demand.unique_postings)} postings`} />
        <Metric color="sea" value={`${number(skills.analyzed_postings)} / ${number(skills.eligible_postings)}`}
          name="Skills coverage" detail="Analyzed / eligible postings" />
      </dl>
    </div>
    {partial && <Notice title="Partial analysis">Some evidence is incomplete. Review section-level coverage before applying the findings.</Notice>}
  </section>
}

function Distribution({ title, items, denominator, color }: { title: string, items: Count[], denominator: number, color: string }) {
  const [firstItems, remaining] = [items.slice(0, 5), items.slice(5)]
  function rows(rowsToShow: Count[]) {
    return <ul className={`bar-list bars-${color}`}>{rowsToShow.map(({ label: name, count }, index) => <li key={`${name}-${index}`}>
      <div><span>{name}</span><strong>{number(count)}</strong></div>
      <span className="bar-track" aria-hidden="true"><span style={{ width: `${denominator ? Math.min(100, 100 * count / denominator) : 0}%` }} /></span>
    </li>)}</ul>
  }
  return <div className="surface report-panel"><h3>{title}</h3>
    {items.length ? <><p className="muted">Share of {number(denominator)} analyzed postings</p>{rows(firstItems)}
      {!!remaining.length && <details className="disclosure"><summary>Show all {number(items.length)} entries</summary>{rows(remaining)}</details>}</>
      : <p className="muted">No distribution was available in the retained evidence.</p>}
  </div>
}

export function Demand({ demand }: { demand: Analysis['demand'] }) {
  const recency = demand.recency.map((item) => ({ count: item.count, name: `${item.days} days` }))
  const axisStep = Math.max(1, Math.ceil(Math.max(demand.valid_recency, ...recency.map(({ count }) => count ?? 0)) / 4))
  const axisMax = axisStep * 4
  const hasChart = recency.some(({ count }) => count !== null)
  return <Section id="demand" title="Hiring demand" description="The composition of relevant postings in this search.">
    <div className="report-grid demand-grid">
      <div className="surface report-panel recency-panel"><h3>Posting recency</h3>
        <p className="muted">Cumulative windows using {number(demand.valid_recency)} postings with valid dates.</p>
        {hasChart && <div className="recency-chart" aria-hidden="true">
          <div className="recency-axis">{Array.from({ length: 5 }, (_, index) => <span key={index}>{number(axisStep * (4 - index))}</span>)}</div>
          <div className="recency-plot">
            {recency.map(({ name, count }) => <div key={name} className="recency-column" title={count === null ? 'Last ' + name + ' · Unavailable' : 'Last ' + name + ' · ' + number(count) + ' postings'}>
              <div className="recency-bar" style={{ height: `${100 * (count ?? 0) / axisMax}%` }}>
                <span>{count === null ? '—' : number(count)}</span>
              </div>
              <span className="recency-period">{name}</span>
            </div>)}
          </div>
        </div>}
        <dl className={hasChart ? 'sr-only' : 'recency-values'}>{recency.map(({ name, count }) => <div key={name}><dt>Last {name}</dt><dd>{count === null ? 'Unavailable' : number(count)}</dd></div>)}</dl>
        {!!(demand.missing_dates || demand.future_dates || demand.outside_search_window) && <p className="small muted">{number(demand.missing_dates)} missing dates · {number(demand.future_dates)} future dates · {number(demand.outside_search_window)} outside the search window</p>}
      </div>
      <Distribution title="Posted titles" items={demand.titles} denominator={demand.unique_postings} color="blue" />
      <Distribution title="Seniority" items={demand.seniority} denominator={demand.unique_postings} color="sea" />
      <Distribution title="Geographic distribution" items={demand.geography} denominator={demand.unique_postings} color="coral" />
      <div className="span-full">
        <Distribution title="Listed employer concentration" items={demand.employers} denominator={demand.unique_postings} color="apricot" />
        <p className="small muted panel-footnote">Employer names are supplied by postings. A name may represent a recruiter or intermediary.</p>
      </div>
    </div>
  </Section>
}

function money(amount: string, currency: string) {
  try { return new Intl.NumberFormat('en', { style: 'currency', currency, currencyDisplay: 'code', maximumFractionDigits: 2, minimumFractionDigits: 0 }).format(Number(amount)) }
  catch { return `${currency} ${amount}` }
}

export function Compensation({ report }: { report: MarketReport }) {
  const { compensation: pay, quality } = report.analysis
  const hasRange = pay.p25 !== null && pay.p75 !== null && pay.currency
  return <Section id="compensation" title="Compensation" description="Disclosed pay and the subset suitable for comparison.">
    <div className="report-grid compensation-grid">
      <div className="report-panel salary-evidence">
        <h3>Salary evidence</h3>
        <dl className="facts compact-facts">
          <div className="disclosure-metric">
            {pay.disclosure_rate !== null && <svg aria-hidden="true" viewBox="0 0 40 40" fill="none">
              <circle cx="20" cy="20" r="16" stroke="var(--pay-track)" strokeWidth="4" />
              <circle cx="20" cy="20" r="16" pathLength="100" stroke="var(--data-coral)" strokeWidth="4"
                strokeDasharray={`${100 * pay.disclosure_rate} 100`} transform="rotate(-90 20 20)" />
            </svg>}
            <dt>Disclosure rate</dt><dd>{pay.disclosure_rate === null ? 'Unavailable' : percent(pay.disclosure_rate)}</dd>
          </div>
          <div><dt>Disclosed salaries</dt><dd>{number(pay.disclosed_count)}</dd></div>
          <div><dt>Comparable salaries</dt><dd>{number(pay.comparable_count)}</dd></div>
          <div><dt>Provider estimates</dt><dd>{number(pay.estimated_count)}</dd></div>
          <div><dt>Confidence</dt><dd>{label(quality.salary_confidence ?? 'low')}</dd></div>
        </dl>
      </div>
      <div className="report-panel salary-panel">
        <h3>Comparable pay</h3>
        {pay.median !== null && pay.currency ? <>
          <div className="salary-amount">{money(pay.median, pay.currency)}</div><p className="muted">Median {pay.period ? `· ${label(pay.period)}` : ''}</p>
        </> : <p className="salary-empty">Insufficient comparable salary evidence</p>}
        {hasRange && <p>Middle 50% · {money(pay.p25!, pay.currency!)} – {money(pay.p75!, pay.currency!)}</p>}
        <p className="muted">{report.salary_recommendation_reason}</p>
      </div>
    </div>
    {pay.seniority_bias_possible && <Notice title="Possible seniority bias">The disclosed or comparable salaries may overrepresent some seniority levels.</Notice>}
    <details className="surface disclosure evidence-disclosure">
      <summary>Exclusions, seniority and normalization</summary>
      <div className="report-grid">
        <div><h3>Exclusion reasons</h3>{Object.keys(pay.exclusions).length ? <dl className="facts compact-facts">
          {Object.entries(pay.exclusions).map(([reason, count]) => <div key={reason}><dt>{label(reason)}</dt><dd>{number(count)}</dd></div>)}
        </dl> : <p className="muted">No exclusions were recorded.</p>}</div>
        <div><h3>Seniority coverage</h3><p className="muted">Disclosed · {pay.disclosed_seniority?.map((item) => `${item.label} (${item.count})`).join(', ') || 'Unavailable'}{pay.disclosed_seniority_unknown ? ` · ${pay.disclosed_seniority_unknown} unknown` : ''}</p>
          <p className="muted">Comparable · {pay.comparable_seniority?.map((item) => `${item.label} (${item.count})`).join(', ') || 'Unavailable'}</p>
        </div>
      </div>
      <ul className="text-list">{pay.assumptions.map((text, index) => <li key={index}>{text}</li>)}</ul>
      {!!pay.rates_used.length && <ul className="text-list">{pay.rates_used.map((rate) => <li key={`${rate.base}-${rate.quote}-${rate.as_of}`}>{rate.base} → {rate.quote} · {rate.rate} · {date(rate.as_of)} · {rate.source}</li>)}</ul>}
    </details>
  </Section>
}

function SkillRows({ skills, denominator }: { skills: Skill[], denominator: number }) {
  return <table className="skill-table">
    <caption className="sr-only">Skill mentions in {number(denominator)} analyzed postings</caption>
    <thead><tr><th scope="col">Skill</th><th scope="col">Observed</th><th scope="col">Required</th><th scope="col">Preferred</th></tr></thead>
    <tbody>{skills.map((skill) => <tr key={skill.skill}>
      <th scope="row">{skill.skill}</th>
      <td className="skill-observed">
        <span>{number(skill.postings)}<span className="skill-denominator"> / {number(denominator)}</span></span>
        <span className="bar-track" aria-hidden="true"><span style={{ width: `${denominator ? Math.min(100, 100 * skill.postings / denominator) : 0}%` }} /></span>
      </td>
      <td>{number(skill.required)}</td><td>{number(skill.preferred)}</td>
    </tr>)}</tbody>
  </table>
}

export function Skills({ report }: { report: MarketReport }) {
  const { skills, quality } = report.analysis
  const frequencies = skills.frequencies ?? []
  const failed = skills.failed_batches?.length ?? 0
  const incomplete = skills.analyzed_postings < skills.eligible_postings || failed > 0
  return <Section id="skills" title="Skills intelligence" description="Skill mentions observed in the analyzed postings.">
    <div className="surface report-panel skill-panel">
      <div className="panel-title"><h3>Observed skill frequency</h3><span className="tag tag-neutral">{label(quality.skill_confidence ?? 'low')} confidence</span></div>
      <p className="muted">{number(skills.analyzed_postings)} of {number(skills.eligible_postings)} eligible postings analyzed, across {number(skills.total_postings)} retained postings. Required and preferred counts reflect wording in those postings.</p>
      {incomplete && <Notice title="Partial skill coverage">Some eligible descriptions were not analyzed.{failed > 0 && ` ${number(failed)} extraction ${failed === 1 ? 'batch' : 'batches'} failed.`}</Notice>}
      {frequencies.length ? <>
        <SkillRows skills={frequencies.slice(0, 8)} denominator={skills.analyzed_postings} />
        {frequencies.length > 8 && <details className="disclosure"><summary>Show all {number(frequencies.length)} skills</summary><SkillRows skills={frequencies.slice(8)} denominator={skills.analyzed_postings} /></details>}
      </> : <p className="empty-inline">No skill mentions could be reported from this evidence.</p>}
    </div>
  </Section>
}

export function Recommendations({ report }: { report: MarketReport }) {
  const salary = report.salary_recommendation
  return <Section id="recommendations" title="Recommendations & outlook">
    <div className="outlook">
      <div><p className="eyebrow">Posting-based outlook</p><h3>{report.hiring_outlook}</h3></div>
      <div><span className="tag tag-neutral">{label(report.hiring_outlook_confidence)} confidence</span><p>{report.hiring_outlook_reason}</p>
        <p className="small muted">This estimate reflects posting evidence. Candidate supply and time to hire were not measured.</p></div>
    </div>
    <div className="surface report-panel recommendation-panel">
      <div className="text-group"><h3>Suggested title</h3><p className="recommended-title">{report.recommended_title}</p>{report.recommended_title_reason && <p className="muted">{report.recommended_title_reason}</p>}</div>
      <div className="text-group"><h3>Salary recommendation</h3>{salary && <p className="recommended-title">{money(salary.lower, salary.currency)} – {money(salary.upper, salary.currency)} · {label(salary.period)} · {number(salary.sample_size)} comparable postings</p>}<p className="muted">{report.salary_recommendation_reason}</p></div>
      <div className="text-group"><h3>Priority skills</h3>
        {report.priority_skills.length ? <ul className="chip-list">{report.priority_skills.map(({ skill, postings }) => <li className="tag tag-neutral" key={skill}>{skill} · {number(postings)}</li>)}</ul> : <p className="muted">No priority skills were supported by the evidence.</p>}
      </div>
      {!!report.recommendations.length && <div className="text-group"><h3>Hiring strategy</h3><ul className="text-list">{report.recommendations.map((text, index) => <li key={index}>{text}</li>)}</ul></div>}
    </div>
  </Section>
}

export function Evidence({ report }: { report: MarketReport }) {
  const notes = report.run_notes
  const { quality, skills } = report.analysis
  const collection = notes.collection
  const limitations = [...new Set([...notes.limitations, ...notes.warnings])]
  return <Section id="evidence" title="Evidence & methodology" description="Trace the search, its evidence and the constraints behind this brief.">
    <div className="surface evidence-panels">
      <details className="disclosure" open={limitations.length > 0}><summary>Quality and limitations</summary>
        <dl className="facts compact-facts">
          <div><dt>Collection status</dt><dd>{label(notes.collection_status)}</dd></div>
          <div><dt>Evidence provenance</dt><dd>{number(quality.provenance.live ?? 0)} live · {number(quality.provenance.cached ?? 0)} cached · {number(quality.provenance.mock ?? 0)} mock</dd></div>
          <div><dt>Analysis reference date</dt><dd>{date(quality.reference_at)}</dd></div>
          <div><dt>Demand confidence</dt><dd>{label(quality.demand_confidence ?? 'low')}</dd></div>
          <div><dt>Evidence target</dt><dd>{quality.collection_sufficient == null ? 'Unknown' : quality.collection_sufficient ? 'Minimum met' : 'Below minimum'}</dd></div>
          <div><dt>Provider failure</dt><dd>{quality.provider_failure ? 'Recorded' : 'None recorded'}</dd></div>
          <div><dt>Description coverage</dt><dd>{number(quality.description_postings)} descriptions · {number(quality.snippet_postings)} snippets</dd></div>
          <div><dt>Current possible duplicates</dt><dd>{number(quality.possible_duplicates)}</dd></div>
          <div><dt>Historical possible duplicates</dt><dd>{quality.historical_possible_duplicates == null ? 'Unavailable' : number(quality.historical_possible_duplicates)}</dd></div>
          <div><dt>Current analysis duplicate findings</dt><dd>{number(quality.analysis_duplicate_pairs ?? 0)} pairs · {number(quality.analysis_confirmed_duplicate_postings ?? 0)} confirmed duplicate postings</dd></div>
          <div><dt>Report generation</dt><dd>{label({ deterministic_fallback: 'deterministic_fallback', deterministic_sandbox: 'deterministic_sandbox', model_selection: 'model_selected_evidence' }[report.source])}</dd></div>
          {notes.collection_failure && <div><dt>Collection failure</dt><dd>{label(notes.collection_failure.code)}</dd></div>}
        </dl>
        {!!limitations.length && <ul className="text-list">{limitations.map((text) => <li key={text}>{text}</li>)}</ul>}
        {!!skills.failed_batches?.length && <p className="small muted">{number(skills.failed_batches.length)} failed skill batches · {number(skills.rejected_mentions)} rejected mentions</p>}
      </details>
      <details className="disclosure"><summary>Requests and clarification</summary>
        <h3>Original request</h3><RequestDetails request={notes.original_request} />
        {notes.resolved_request && <><h3>Resolved request</h3><RequestDetails request={notes.resolved_request} /></>}
        {notes.clarification_history.map((round, index) => <div className="text-group" key={index}><h3>Clarification round {index + 1}</h3>
          <dl className="facts">{round.questions.map((question) => <div key={question.id}><dt>{question.question}</dt><dd>{round.answers?.find((answer) => answer.question_id === question.id)?.answer ?? 'No answer recorded'}</dd></div>)}</dl>
        </div>)}
      </details>
      <details className="disclosure"><summary>Search execution and filtering</summary>
        {notes.executed_search_summary && <p>{notes.executed_search_summary}</p>}
        <p className="small muted">Provider-reported results are query-level estimates. They can overlap across searches.</p>
        <dl className="facts compact-facts">
          <div><dt>Provider requests</dt><dd>{number(notes.search_attempts.reduce((total, { outcome }) => total + outcome.requests_used, 0))}</dd></div>
          <div><dt>Raw collected</dt><dd>{number(collection.raw ?? 0)}</dd></div>
          <div><dt>Retained after filtering</dt><dd>{number(collection.retained ?? 0)}</dd></div>
          <div><dt>Removed duplicates</dt><dd>{number(collection.duplicates ?? 0)}</dd></div>
          <div><dt>Excluded as irrelevant</dt><dd>{number(collection.irrelevant ?? 0)}</dd></div>
          <div><dt>Invalid upstream postings</dt><dd>{number(collection.invalid_upstream ?? 0)}</dd></div>
        </dl>
        {!!notes.search_attempts.length && <ul className="execution-list">
          {notes.search_attempts.map(({ query, outcome, collected }, index) => <li key={index}>
            <strong>{query.keywords}</strong><p className="muted">{geography(query.location)}{query.max_days_old ? ` · Up to ${query.max_days_old} days old` : ''}</p>
            <p>{label(outcome.provider)} · {label(outcome.origin)} · {label(outcome.stop_reason)} · {number(outcome.requests_used)} requests</p>
            <p>{number(collected)} collected · Provider-reported search results {outcome.reported_count == null ? 'unavailable' : number(outcome.reported_count)}</p>
          </li>)}
        </ul>}
        {Object.keys(collection.exclusions ?? {}).length > 0 && <div className="text-group"><h3>Filter breakdown</h3><dl className="facts compact-facts">{Object.entries(collection.exclusions ?? {}).map(([reason, count]) => <div key={reason}><dt>{label(reason)}</dt><dd>{number(count)}</dd></div>)}</dl></div>}
        {Object.keys(collection.duplicate_reasons ?? {}).length > 0 && <div className="text-group"><h3>Deduplication breakdown</h3><dl className="facts compact-facts">{Object.entries(collection.duplicate_reasons ?? {}).map(([reason, count]) => <div key={reason}><dt>{label(reason)}</dt><dd>{number(count)}</dd></div>)}</dl></div>}
      </details>
      <details className="disclosure"><summary>Plans, assumptions and insight evidence</summary>
        <h3>Final search plan</h3><PlanDetails plan={report.search_plan} />
        {notes.original_plan && <><h3>Original plan</h3><PlanDetails plan={notes.original_plan} /></>}
        {!!notes.revisions.length && <ul className="text-list">{notes.revisions.map((revision, index) => <li key={index}>{revision.reason}</li>)}</ul>}
        {!!notes.assumptions.length && <ul className="text-list">{notes.assumptions.map((text, index) => <li key={index}>{text}</li>)}</ul>}
        <ul className="execution-list">{report.insights.map((insight, index) => <li key={index}>
          <strong>{insight.statement}</strong><p className="muted">{number(insight.evidence_count)}{insight.denominator ? ` / ${number(insight.denominator)}` : ''} supporting postings · {label(insight.confidence)} confidence</p>
          {!!insight.posting_ids?.length && <p className="mono small break-word">{insight.posting_ids.join(', ')}</p>}
        </li>)}</ul>
      </details>
    </div>
  </Section>
}
