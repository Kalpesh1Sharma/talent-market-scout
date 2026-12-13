import type { MarketReport, Pending, Run, SearchPlan } from '../api/client'

export const runId = '12345678-abcd-4321-8765-123456789abc'
export const now = '2026-12-13T10:00:00Z'
export const original = { role: 'Engineer', location: 'Texas, USA', preferences: { required_skills: [] } }
export const resolved = { ...original, role: 'Mechanical Engineer' }
export const plan: SearchPlan = {
  primary_role: resolved.role, title_variants: ['Mechanical Engineer'], location: { country: 'us', locality: 'Texas' },
  date_range: { start: '2026-11-14', end: '2026-12-13' }, target_posting_count: 4,
  preferences: { required_skills: [] }, assumptions: ['Use Texas as the geographic boundary.'], rationale: 'Search the confirmed discipline.',
}
export const clarification: Pending = {
  interaction_id: 'checkpoint-discipline',
  interaction: { type: 'clarification', request: original, reason: 'The discipline changes the search.', questions: [
    { id: 'discipline-id', question: 'Which engineering discipline?', choices: ['Mechanical Engineer', 'Electrical Engineer'] },
  ] },
}
export const followup: Pending = {
  interaction_id: 'checkpoint-focus',
  interaction: { type: 'clarification', request: original, reason: 'Confirm the hiring focus.', questions: [
    { id: 'focus-id', question: 'What focus should we use?', choices: [] },
  ] },
}
export const approval: Pending = { interaction_id: 'checkpoint-plan', interaction: { type: 'plan_approval', plan } }

const collection = { raw: 0, invalid_upstream: 0, duplicates: 0, irrelevant: 0, retained: 0, suspected_duplicates: 0 }

export function makeRun(status: Run['run']['status'], pending: Pending | null = null, reportStatus: Run['report_status'] = null): Run {
  return {
    thread_id: runId, run: { run_id: runId, started_at: now, status, provider_requests: 0 }, request: original,
    resolved_request: status === 'awaiting_clarification' ? null : resolved, pending, report_status: reportStatus,
    collection: { ...collection, retained: reportStatus === 'ready' ? 4 : 0 },
  }
}

export function makeReport(version = 1): MarketReport {
  const title = { label: resolved.role, count: 4 }
  const sql = { skill: 'CAD', postings: 2, required: 1, preferred: 1, category: 'technology', contextual_evidence: 2 } as const
  return {
    run_id: runId, version, generated_at: now, source: 'deterministic_fallback', search_plan: plan,
    executive_summary: ['Four relevant postings were retained for Mechanical Engineer in Texas.', 'Compensation evidence is limited.'],
    insights: [{ statement: 'All four relevant titles matched the confirmed role.', evidence_count: 4, confidence: 'medium', denominator: 4 }],
    recommended_title: resolved.role, salary_recommendation: null, salary_recommendation_reason: 'No comparable pay was available.',
    priority_skills: [sql], recommendations: ['Confirm the target seniority with the hiring team.'],
    hiring_outlook: 'Competitive', hiring_outlook_confidence: 'low', hiring_outlook_reason: 'Posting evidence provides a limited estimate.',
    analysis: {
      demand: {
        unique_postings: 4, valid_recency: 4, missing_dates: 0, future_dates: 0, outside_search_window: 0,
        recency: [{ days: 7, count: 2 }, { days: 14, count: 3 }, { days: 30, count: 4 }],
        known_employer_postings: 3, distinct_employers: 2, employers: [{ label: 'Example employer', count: 2 }],
        titles: [title], seniority: [], geography: [{ label: 'Austin, Texas', count: 4 }],
      },
      compensation: {
        disclosed_count: 1, estimated_count: 0, unknown_count: 3, disclosure_rate: .25,
        comparable_count: 0, currency: null, period: null, median: null, p25: null, p75: null,
        exclusions: { missing_currency_or_period: 1 }, rates_used: [], seniority_bias_possible: true, disclosed_seniority_unknown: 0, assumptions: [],
      },
      skills: { total_postings: 4, eligible_postings: 4, analyzed_postings: 2, failed_batches: ['batch-a'], rejected_mentions: 0, multi_requirement_postings: 0, frequencies: [sql] },
      quality: {
        reference_at: now, provenance: { live: 0, cached: 0, mock: 4 }, collection_sufficient: false, provider_failure: false,
        possible_duplicates: 0, description_postings: 4, snippet_postings: 4, demand_confidence: 'medium', salary_confidence: 'low', skill_confidence: 'low',
        analysis_duplicate_pairs: 0, analysis_confirmed_duplicate_postings: 0,
        recency_coverage: 1, salary_disclosure_coverage: .25, comparable_salary_coverage: 0,
        skill_coverage: .5, geography_coverage: 1, seniority_coverage: 0,
      },
      partial: true,
    },
    run_notes: {
      collection_status: 'partial', collection_failure: null, original_request: original, resolved_request: resolved,
      clarification_history: [], original_plan: plan, revisions: [], collection: { ...collection, raw: 4, retained: 4 },
      search_attempts: [], assumptions: [], warnings: [], limitations: ['The evidence sample is below the collection minimum.'],
    },
  }
}
