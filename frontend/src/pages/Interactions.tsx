import { ArrowRight, Check, PencilLine } from 'lucide-react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import type { HiringRequest, Pending, Resume, SearchPlan } from '../api/client'
import { Button, date, label, Notice, number } from '../components/ui'

type Interaction = Pending['interaction']
type Clarification = Extract<Interaction, { type: 'clarification' }>
type Reply = Resume['reply']

const countries = new Intl.DisplayNames('en', { type: 'region' })
export function geography(location: SearchPlan['location']) {
  const country = /^[A-Z]{2}$/i.test(location.country) ? countries.of(location.country.toUpperCase()) : location.country
  return [location.locality, country].filter(Boolean).join(', ')
}

export function RequestDetails({ request }: { request: HiringRequest }) {
  const prefs = request.preferences
  return <dl className="facts">
    <div><dt>Role</dt><dd>{request.role}</dd></div>
    <div><dt>Location</dt><dd>{request.location ?? 'Unspecified'}</dd></div>
    {request.reporting_currency && <div><dt>Reporting currency</dt><dd>{request.reporting_currency}</dd></div>}
    <PreferenceDetails preferences={prefs} />
  </dl>
}

function PreferenceDetails({ preferences }: { preferences: HiringRequest['preferences'] }) {
  if (!preferences) return null
  const fields = [
    ['Seniority', preferences.seniority],
    ['Work arrangement', preferences.work_arrangement && label(preferences.work_arrangement)],
    ['Employment type', preferences.employment_type],
    ['Required skills', preferences.required_skills?.join(', ')],
    ['Notes', preferences.notes],
  ]
  return <>{fields.map(([name, value]) => value && <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</>
}

export function PlanDetails({ plan }: { plan: SearchPlan }) {
  return <>
    <dl className="facts">
      <div><dt>Title variants</dt><dd className="chip-list">{plan.title_variants.map((title) => <span className="tag tag-neutral" key={title}>{title}</span>)}</dd></div>
      <div><dt>Geography</dt><dd>{geography(plan.location)}</dd></div>
      <div><dt>Date range</dt><dd>{date(plan.date_range.start)} – {date(plan.date_range.end)}</dd></div>
      <div className="plan-target"><dt>Target posting count</dt><dd>{number(plan.target_posting_count)}</dd></div>
      <PreferenceDetails preferences={plan.preferences} />
    </dl>
    {plan.rationale && <div className="text-group"><h3>Search rationale</h3><p>{plan.rationale}</p></div>}
    {!!plan.assumptions?.length && <div className="text-group"><h3>Assumptions</h3><ul className="text-list">{plan.assumptions.map((text) => <li key={text}>{text}</li>)}</ul></div>}
  </>
}

export function ClarificationForm({ interaction, busy, onReply, allowOther = true }: { interaction: Clarification, busy: boolean, onReply: (reply: Reply) => void, allowOther?: boolean }) {
  const [answers, setAnswers] = useState<Record<string, string>>({})
  const [custom, setCustom] = useState<Record<string, boolean>>({})
  const [invalid, setInvalid] = useState<string[]>([])

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const replies = interaction.questions.map(({ id }) => ({ question_id: id, answer: answers[id]?.trim() ?? '' }))
    const missing = replies.filter(({ answer }) => !answer).map(({ question_id }) => question_id)
    setInvalid(missing)
    if (!missing.length) onReply({ type: 'clarification', answers: replies })
  }

  return <form className="checkpoint clarification" onSubmit={submit} noValidate>
    <header className="checkpoint-heading">
      <h2>Clarify the request</h2>
      <p>{interaction.reason}</p>
    </header>
    <details className="disclosure"><summary>Original request</summary><RequestDetails request={interaction.request} /></details>
    {interaction.questions.map((question, index) => {
      const choices = question.choices ?? []
      const { id } = question
      const invalidId = `question-${index}-error`
      return <fieldset key={id} className="question" disabled={busy}>
        <legend><span className="question-number" aria-hidden="true">{String(index + 1).padStart(2, '0')}</span>{question.question}</legend>
        <div className="question-options">
          {choices.map((choice) => <label className="radio-option" key={choice}>
            <input type="radio" name={`question-${index}`} checked={!custom[id] && answers[id] === choice} onChange={() => {
              setCustom((current) => ({ ...current, [id]: false }))
              setAnswers((current) => ({ ...current, [id]: choice }))
            }} />{choice}
          </label>)}
          {allowOther && !!choices.length && <label className="radio-option">
            <input type="radio" name={`question-${index}`} checked={Boolean(custom[id])} onChange={() => {
              setCustom((current) => ({ ...current, [id]: true }))
              setAnswers((current) => ({ ...current, [id]: '' }))
            }} />Other answer
          </label>}
          {(!choices.length || custom[id]) && <input aria-label={choices.length ? `Custom answer for ${question.question}` : question.question}
            placeholder="Enter your answer" value={answers[id] ?? ''} aria-invalid={invalid.includes(id)}
            aria-describedby={invalid.includes(id) ? invalidId : undefined}
            onChange={(event) => setAnswers((current) => ({ ...current, [id]: event.target.value }))} />}
          {invalid.includes(id) && <p className="field-error" id={invalidId} role="alert">Answer this question to continue.</p>}
        </div>
      </fieldset>
    })}
    <div className="checkpoint-actions"><Button type="submit" disabled={busy} end={<ArrowRight size={17} />}>Submit answers</Button></div>
  </form>
}

export function ApprovalForm({ plan, busy, onReply, allowEdits = true }: { plan: SearchPlan, busy: boolean, onReply: (reply: Reply) => void, allowEdits?: boolean }) {
  const [editing, setEditing] = useState(false)
  const [confirmCancel, setConfirmCancel] = useState(false)
  const [error, setError] = useState('')

  function edit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const titles = String(data.get('titles')).split('\n').map((title) => title.trim()).filter(Boolean)
    const start = String(data.get('start'))
    const end = String(data.get('end'))
    const target = Number(data.get('target'))
    if (!titles.length || titles.length > 6 || new Set(titles.map((title) => title.toLowerCase().replace(/\s+/g, ' '))).size !== titles.length) {
      setError('Enter one to six distinct title variants.')
    } else if (!start || !end || start > end) {
      setError('Enter a date range with the start on or before the end.')
    } else if (!Number.isSafeInteger(target) || target < 1) {
      setError('Enter a positive whole number for the posting target.')
    } else {
      setError('')
      const edits = {
        title_variants: JSON.stringify(titles) !== JSON.stringify(plan.title_variants) ? titles : undefined,
        date_range: start !== plan.date_range.start || end !== plan.date_range.end ? { start, end } : undefined,
        target_posting_count: target !== plan.target_posting_count ? target : undefined,
      }
      if (Object.values(edits).some((value) => value !== undefined)) onReply({ type: 'plan_approval', decision: 'edit', edits })
      else setError('Change a title, date or target, or approve the original plan.')
    }
  }

  return <section className="checkpoint approval">
    <header className="checkpoint-heading">
      <h2>Review the proposed search</h2>
      <p>{allowEdits ? 'Approving this plan starts collection. You can edit titles, dates and the posting target within the original scope.'
        : 'Approve the fixed plan to collect fictional postings, or cancel the search.'}</p>
    </header>
    <div className="plan-sheet"><PlanDetails plan={plan} /></div>
    {editing && <form className="edit-plan" onSubmit={edit} noValidate>
      <h3>Edit the search plan</h3>
      <fieldset disabled={busy} className="preferences-fields">
        <div className="field span-full"><label htmlFor="edit-titles">Title variants</label><textarea id="edit-titles" name="titles" rows={4} defaultValue={plan.title_variants.join('\n')} /><small className="muted">Enter one title per line.</small></div>
        <div className="field"><label htmlFor="edit-start">Start date</label><input id="edit-start" name="start" type="date" defaultValue={plan.date_range.start} /></div>
        <div className="field"><label htmlFor="edit-end">End date</label><input id="edit-end" name="end" type="date" defaultValue={plan.date_range.end} /></div>
        <div className="field"><label htmlFor="edit-target">Target posting count</label><input id="edit-target" name="target" type="number" min={1} step={1} defaultValue={plan.target_posting_count} /></div>
      </fieldset>
      {error && <Notice danger>{error}</Notice>}
      <div className="checkpoint-actions">
        <Button type="submit" disabled={busy} end={<Check size={17} />}>Approve edited plan</Button>
        <Button variant="quiet" disabled={busy} onClick={() => { setEditing(false); setError('') }}>Discard edits</Button>
      </div>
    </form>}
    {!editing && !confirmCancel && <div className="checkpoint-actions">
      <Button disabled={busy} end={<ArrowRight size={17} />} onClick={() => onReply({ type: 'plan_approval', decision: 'approve' })}>Approve search</Button>
      {allowEdits && <Button variant="secondary" disabled={busy} onClick={() => setEditing(true)}><PencilLine size={16} aria-hidden="true" />Edit plan</Button>}
      <Button variant="quiet" disabled={busy} onClick={() => setConfirmCancel(true)}>Cancel research</Button>
    </div>}
    {confirmCancel && <div className="checkpoint-actions">
      <p>Cancel this research before collection starts?</p>
      <Button variant="danger" disabled={busy} onClick={() => onReply({ type: 'plan_approval', decision: 'cancel' })}>Confirm cancellation</Button>
      <Button variant="secondary" disabled={busy} onClick={() => setConfirmCancel(false)}>Keep reviewing</Button>
    </div>}
  </section>
}
