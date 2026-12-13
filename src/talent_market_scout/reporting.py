import re

from talent_market_scout.analysis_models import MarketAnalysis
from talent_market_scout.domain import Confidence, HiringOutlook, HiringRequest, Insight, PostingCount, SalaryPeriod, SearchPlan
from talent_market_scout.scope import ScopeValidationError, validate_title_variant
from talent_market_scout.skills import priority_skills
from talent_market_scout.state import MarketReport, RecommendedSalary, ReportDraft, ReportNotes, ReportSource, ScoutState

LIMITATIONS = [
    "This is a scoped sample of observed postings. Posting volume does not measure hires, total demand, or historical growth.",
    "The outlook is a proxy based on visible posting activity and job requirements. Candidate supply, applications, and time to hire were not measured.",
    "Skill frequencies are counts of supported mentions in analyzed descriptions. A missing mention does not establish absence.",
    "Description snippets, missing fields, potential duplicates, and search limits can affect coverage.",
]


def evidence_metrics(analysis: MarketAnalysis) -> dict[str, Insight]:
    demand, salary, skills, quality = analysis.demand, analysis.compensation, analysis.skills, analysis.quality
    metrics = {}

    def add(key: str, statement: str, count: int, confidence: Confidence, denominator: int) -> None:
        if count:
            metrics[key] = Insight(
                metric_id=key, statement=statement, evidence_count=count, confidence=confidence, denominator=denominator,
            )

    total = demand.unique_postings
    add("demand.retained", f"The scoped search retained {total} relevant unique postings.", total, quality.demand_confidence, total)
    employer_coverage = demand.known_employer_postings / total if total else 0
    employer_confidence = quality.demand_confidence
    if employer_coverage < 0.5:
        employer_confidence = Confidence.LOW
    elif employer_coverage < 0.8 and employer_confidence is Confidence.HIGH:
        employer_confidence = Confidence.MEDIUM
    add(
        "demand.employers",
        f"{demand.known_employer_postings} postings identified {demand.distinct_employers} distinct known employers.",
        demand.known_employer_postings, employer_confidence, total,
    )
    if demand.employers:
        leader = demand.employers[0]
        add(
            "demand.employer_concentration",
            f"{leader.label} accounted for {leader.count} of {demand.known_employer_postings} postings with a known employer.",
            leader.count, employer_confidence if leader.count >= 3 else Confidence.LOW, demand.known_employer_postings,
        )
    window = next((window for window in demand.recency if window.count), None)
    if window is not None:
        assert window.count is not None
        add(
            f"demand.recency_{window.days}",
            f"{window.count} of {demand.valid_recency} postings with usable dates fell in the last {window.days} UTC calendar days.",
            window.count, quality.demand_confidence if window.count >= 3 else Confidence.LOW, demand.valid_recency,
        )
    add(
        "compensation.disclosed",
        f"{salary.disclosed_count} postings disclosed salary and {salary.comparable_count} supported normalization.",
        salary.disclosed_count, quality.salary_confidence, total,
    )
    if salary.median is not None:
        add(
            "compensation.median",
            f"The descriptive annual midpoint median was {salary.currency} {salary.median:,.2f} "
            f"across {salary.comparable_count} comparable postings.",
            salary.comparable_count, quality.salary_confidence, salary.disclosed_count,
        )
    for index, frequency in enumerate(skills.frequencies[:6], start=1):
        add(
            f"skills.{index}",
            f"{frequency.skill} appeared in {frequency.postings} of {skills.analyzed_postings} successfully analyzed postings"
            f" ({frequency.required} required and {frequency.preferred} preferred).",
            frequency.postings, _skill_insight_confidence(frequency.postings, quality.skill_confidence), skills.analyzed_postings,
        )
    return metrics


def _skill_insight_confidence(support: int, coverage_confidence: Confidence) -> Confidence:
    if support < 3:
        return Confidence.LOW
    if support < 8 and coverage_confidence is Confidence.HIGH:
        return Confidence.MEDIUM
    return coverage_confidence


def _recommended_title(analysis: MarketAnalysis, plan: SearchPlan) -> tuple[str, str]:
    primary = plan.primary_role or plan.title_variants[0]
    if analysis.demand.titles:
        leading = analysis.demand.titles[0]
        total = analysis.demand.unique_postings
        if leading.count >= 3 and leading.count / total >= 0.4 and (
            len(analysis.demand.titles) == 1 or leading.count > analysis.demand.titles[1].count
        ):
            try:
                validate_title_variant(leading.label, HiringRequest(role=primary, preferences=plan.preferences), 0)
            except ScopeValidationError:
                pass
            else:
                return leading.label, f"The title appeared in {leading.count} of {total} retained postings and fits the resolved scope."
    return primary, "The observed titles do not establish a dominant title within the resolved scope."


def recommendation_options(analysis: MarketAnalysis, plan: SearchPlan) -> dict[str, str]:
    title, reason = _recommended_title(analysis, plan)
    market = f"{plan.location.locality or 'the country-wide market'} ({plan.location.country.upper()})"
    salary = analysis.compensation
    options = {
        "validate_scope": f"Use {title} in the {market} hiring brief. {reason}",
        "verify_compensation": (
            f"Collect additional {title} ranges in {market} with both bounds, currency, and pay period. "
            f"Only {salary.comparable_count} of {analysis.demand.unique_postings} retained postings provided comparable compensation."
            if salary.comparable_count < 5 or analysis.quality.salary_confidence is Confidence.LOW
            else f"Calibrate the {title} budget for {market} against the indicative band from {salary.comparable_count} comparable postings."
        ),
    }
    skills = priority_skills(analysis.skills, title)
    if skills:
        seen = ", ".join(f"{item.skill} ({item.postings} mentions, {item.required} required)" for item in skills[:3])
        options["validate_skills"] = (
            f"Use {seen} to design {title} screening questions. Review the requirements against "
            f"the {analysis.skills.analyzed_postings} analyzed postings before making them mandatory."
        )
    elif analysis.demand.employers:
        leader = analysis.demand.employers[0]
        options["employer_coverage"] = (
            f"Broaden employer coverage for {title} in {market}. {leader.label} accounted for "
            f"{leader.count} of {analysis.demand.known_employer_postings} employer-identified postings."
        )
    return options


def validate_selection(draft: ReportDraft, metrics: dict[str, Insight], options: dict[str, str]) -> ReportDraft:
    for ids, allowed in (
        (draft.summary_metrics, metrics), (draft.insight_metrics, metrics), (draft.recommendation_ids, options),
    ):
        if len(ids) != len(set(ids)) or any(key not in allowed for key in ids):
            raise ValueError("Unsupported or repeated evidence or recommendation identifier")
    return draft


def fallback_selection(metrics: dict[str, Insight], options: dict[str, str]) -> ReportDraft:
    keys = list(metrics)
    secondary = next((key for key in keys if key.startswith("skills.")), None)
    secondary = secondary or next((key for key in keys if key.startswith("compensation.")), None)
    summary = ["demand.retained"] + ([secondary] if secondary else [])
    recency = next((key for key in keys if key.startswith("demand.recency_")), None)
    selected = [*summary, recency, "demand.employer_concentration", "compensation.disclosed", *keys]
    insights = list(dict.fromkeys(key for key in selected if key in metrics))[:5]
    return ReportDraft(summary_metrics=summary, insight_metrics=insights, recommendation_ids=list(options))


def _outlook(analysis: MarketAnalysis) -> tuple[HiringOutlook, Confidence, str]:
    demand, skills, quality = analysis.demand, analysis.skills, analysis.quality
    week = next(window.count for window in demand.recency if window.days == 7)
    eligible = (
        demand.unique_postings >= 20 and quality.collection_sufficient and not quality.provider_failure
        and not quality.possible_duplicates and not quality.analysis_confirmed_duplicate_postings
        and quality.recency_coverage >= 0.8
        and demand.known_employer_postings / demand.unique_postings >= 0.8 and week is not None
    )
    caveat = "This is a posting-based proxy. Candidate supply and hiring difficulty were not measured."
    if eligible and week >= 5 and demand.distinct_employers >= 8 and quality.skill_coverage >= 0.8 and (
        skills.multi_requirement_postings * 2 >= skills.analyzed_postings
    ):
        return HiringOutlook.HARD_TO_FILL, Confidence.MEDIUM, (
            "The sample showed recent postings across multiple employers and frequent co-occurrence of at least three explicit requirements. "
            + caveat
        )
    if eligible and week <= 2 and demand.distinct_employers <= 5:
        return HiringOutlook.FAVOURABLE, Confidence.MEDIUM, (
            "Few recent postings and a small set of observed hiring employers suggest limited visible employer competition in this sample. "
            + caveat
        )
    if eligible and week >= 5 and demand.distinct_employers >= 8:
        return HiringOutlook.COMPETITIVE, Confidence.MEDIUM, (
            "Recent postings across multiple employers indicate visible competition for this hiring scope. " + caveat
        )
    return HiringOutlook.COMPETITIVE, Confidence.LOW, (
        "The observed sample does not support a directional outlook. Competitive is the neutral proxy category. " + caveat
    )


def verify_analysis(analysis: MarketAnalysis) -> None:
    demand, salary, skills, quality = analysis.demand, analysis.compensation, analysis.skills, analysis.quality
    count = demand.unique_postings
    if (
        quality.provenance.live + quality.provenance.mock + quality.provenance.cached != count
        or demand.valid_recency + demand.future_dates + demand.missing_dates + demand.outside_search_window != count
        or demand.known_employer_postings != sum(item.count for item in demand.employers)
        or demand.distinct_employers != len(demand.employers)
        or demand.known_employer_postings > count
        or any(window.count is not None and window.count > demand.valid_recency for window in demand.recency)
        or [window.days for window in demand.recency] != [7, 14, 30]
        or salary.disclosed_count + salary.estimated_count + salary.unknown_count != count
        or salary.comparable_count + sum(salary.exclusions.values()) != count
        or salary.disclosure_rate != (salary.disclosed_count / count if count else None)
        or not salary.comparable_count <= salary.disclosed_count
        or skills.total_postings != count
        or not skills.multi_requirement_postings <= skills.analyzed_postings <= skills.eligible_postings <= count
        or any(
            item.required + item.preferred > item.postings or item.postings > skills.analyzed_postings
            or item.contextual_evidence > item.postings for item in skills.frequencies
        )
    ):
        raise ValueError("Computed evidence counts are inconsistent")
    if not salary.comparable_count:
        if any(value is not None for value in (salary.currency, salary.period, salary.median, salary.p25, salary.p75)):
            raise ValueError("Salary statistics require comparable observations")
    elif salary.currency is None or salary.period is not SalaryPeriod.YEAR or salary.median is None:
        raise ValueError("Comparable salary observations require a currency, annual period, and median")
    elif salary.comparable_count == 1:
        if salary.p25 is not None or salary.p75 is not None:
            raise ValueError("One observation does not support an interquartile range")
    elif salary.p25 is None or salary.p75 is None or not salary.p25 <= salary.median <= salary.p75:
        raise ValueError("Invalid compensation quantiles")


def build_report(state: ScoutState, draft: ReportDraft, source: ReportSource) -> MarketReport:
    analysis = state["analysis"]
    verify_analysis(analysis)
    metrics = evidence_metrics(analysis)
    options = recommendation_options(analysis, state["search_plan"])
    validate_selection(draft, metrics, options)
    salary = analysis.compensation
    quality = analysis.quality
    band = None
    band_reason = "A defensible salary recommendation is unavailable because comparable compensation evidence is insufficient."
    if quality.salary_confidence is not Confidence.LOW and salary.comparable_count >= 5:
        assert salary.currency and salary.period and salary.p25 and salary.p75
        band = RecommendedSalary(
            lower=salary.p25, upper=salary.p75, period=salary.period, currency=salary.currency,
            sample_size=salary.comparable_count,
        )
        band_reason = "Use the sample's middle 50% as an indicative planning band and verify it against comparable roles."
    outlook, confidence, outlook_reason = _outlook(analysis)
    run = state["run"]
    plan = state["search_plan"]
    title, title_reason = _recommended_title(analysis, plan)
    receipts = state.get("attempts", [])
    executed = "The saved collection has no per-query receipts."
    if receipts:
        count = len(receipts)
        calls = sum(item.outcome.requests_used for item in receipts)
        markets = ", ".join(dict.fromkeys(
            f"{item.query.location.locality or 'country-wide'} ({item.query.location.country.upper()})" for item in receipts
        ))
        executed = (
            f"Recorded {count} {'query' if count == 1 else 'queries'} in {markets} across "
            f"{calls} provider {'call' if calls == 1 else 'calls'}. "
            f"The collection retained {state['collection'].retained} postings."
        )
    warnings = [*state.get("warnings", []), *state.get("report_warnings", [])]
    limitations = list(LIMITATIONS)
    if quality.provenance.mock:
        limitations.append(f"{quality.provenance.mock} postings are mock evidence.")
    if quality.provenance.cached:
        limitations.append(f"{quality.provenance.cached} postings are cached evidence.")
    if quality.provider_failure:
        limitations.append("A provider failure interrupted collection.")
    if salary.seniority_bias_possible:
        limitations.append("The disclosed or comparable salary sample may be affected by seniority composition or missing seniority.")
    if analysis.skills.failed_batches:
        limitations.append("Some skill batches were incomplete or failed. Review extraction coverage.")
    summary_limit = "The findings describe the retrieved sample."
    if analysis.partial:
        summary_limit = f"Skill extraction covered {analysis.skills.analyzed_postings} of {analysis.skills.total_postings} retained postings, limiting skill conclusions."
        warnings.append("Skill analysis is partial. Review posting outcomes and failed batches before using it for screening.")
    elif quality.provenance.mock:
        summary_limit = "The sample includes mock evidence."
    elif quality.provider_failure:
        summary_limit = "A provider failure limited the sample."
    elif band is None:
        summary_limit = "Comparable compensation evidence was too limited for a salary recommendation."
    summary = [metrics[key].statement for key in draft.summary_metrics]
    if source is ReportSource.DETERMINISTIC_SANDBOX:
        sandbox_label = "Synthetic demonstration. All postings and pay evidence are fictional. No live provider calls."
        summary.insert(0, sandbox_label)
        limitations.append(sandbox_label)
    else:
        summary.append(summary_limit)
    return MarketReport(
        run_id=run.run_id, generated_at=state["report_created_at"], version=state.get("report_version", 1),
        source=source, search_plan=plan,
        executive_summary=summary,
        insights=[metrics[key] for key in draft.insight_metrics], analysis=analysis,
        recommended_title=title, recommended_title_reason=title_reason,
        salary_recommendation=band, salary_recommendation_reason=band_reason,
        priority_skills=priority_skills(analysis.skills, title),
        recommendations=[options[key] for key in draft.recommendation_ids],
        hiring_outlook=outlook, hiring_outlook_confidence=confidence, hiring_outlook_reason=outlook_reason,
        run_notes=ReportNotes(
            collection_status=run.status, collection_failure=state.get("failure"),
            original_request=state["request"], resolved_request=state.get("resolved_request"),
            clarification_history=state.get("clarification_history", []), original_plan=state.get("original_plan"),
            revisions=state.get("revisions", []), collection=state["collection"],
            search_attempts=state.get("attempts", []), assumptions=state.get("assumptions", []),
            warnings=list(dict.fromkeys(warnings)), limitations=limitations, executed_search_summary=executed,
        ),
    )


def _md(value: str) -> str:
    normalized = " ".join(value.split())
    normalized = normalized.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\\[\]`*_|])", r"\\\1", normalized)


def _distribution(values: list[PostingCount]) -> str:
    return ", ".join(f"{_md(item.label)} ({item.count})" for item in values[:10]) or "No verified values"


def render_markdown(report: MarketReport) -> str:
    demand = report.analysis.demand
    salary = report.analysis.compensation
    skills = report.analysis.skills
    quality = report.analysis.quality
    notes = report.run_notes
    plan = report.search_plan
    locality = plan.location.locality or "Country-wide"
    lines = [
        f"# Market intelligence for {_md(report.recommended_title)}", "",
        f"{_md(locality)}, {plan.location.country.upper()} · {plan.date_range.start} to {plan.date_range.end}",
        f"Version {report.version} · Generated {report.generated_at.isoformat()}",
        f"Report source **{report.source.value}** · Reference {quality.reference_at.isoformat()}", "",
        "## Executive summary", "",
        " ".join(_md(sentence) for sentence in report.executive_summary), "",
        "## Demand overview", "",
        f"- {demand.unique_postings} retained postings and {demand.distinct_employers} distinct known employers",
        f"- {demand.valid_recency} usable posting dates, {demand.missing_dates} missing, "
        f"{demand.future_dates} future, {demand.outside_search_window} outside the search window",
        f"- Employers — {_distribution(demand.employers)}",
        f"- Titles — {_distribution(demand.titles)}",
        f"- Seniority — {_distribution(demand.seniority)}",
        f"- Geography — {_distribution(demand.geography)}",
    ]
    if quality.provenance.mock:
        label = "Synthetic demonstration" if not (quality.provenance.live or quality.provenance.cached) else "Includes synthetic evidence"
        lines[2:2] = [f"> **{label}.** Fictional evidence is for demonstration only.", ""]
    for window in demand.recency:
        count = str(window.count) if window.count is not None else "Unavailable for this window"
        lines.append(f"- Last {window.days} UTC calendar days — {count}")
    lines.extend([
        "", "## Compensation", "",
        f"- Disclosed by {salary.disclosed_count} of {demand.unique_postings} postings "
        f"({salary.disclosure_rate:.1%})" if salary.disclosure_rate is not None else "- Disclosure rate unavailable",
        f"- {salary.comparable_count} comparable observations, {salary.estimated_count} estimated, {salary.unknown_count} unknown",
    ])
    if salary.median is not None:
        lines.append(f"- Descriptive annual midpoint median — {salary.currency} {salary.median:,.2f}")
    if salary.p25 is not None and salary.p75 is not None:
        lines.append(f"- Descriptive middle 50% — {salary.currency} {salary.p25:,.2f}–{salary.p75:,.2f}")
    for reason, count in salary.exclusions.items():
        lines.append(f"- {count} excluded from normalized statistics due to {_md(reason.replace('_', ' '))}")
    for rate in salary.rates_used:
        lines.append(f"- {rate.base} to {rate.quote} at {rate.rate} on {rate.as_of}, supplied by {_md(rate.source)}")
    lines.extend([
        "", "## Skills", "",
        f"{skills.analyzed_postings} of {skills.total_postings} retained postings successfully analyzed. "
        f"{skills.eligible_postings} had usable input and {skills.rejected_mentions} extracted mentions were rejected.",
        "", "| Skill | Postings | Required | Preferred |", "| --- | ---: | ---: | ---: |",
    ])
    for item in skills.frequencies:
        lines.append(f"| {_md(item.skill)} | {item.postings} | {item.required} | {item.preferred} |")
    if not skills.frequencies:
        lines.append("| No grounded mentions | | | |")
    if skills.batch_failure_reasons:
        lines.extend(["", "Incomplete batches — " + ", ".join(
            f"{_md(batch)} ({_md(reason)})" for batch, reason in skills.batch_failure_reasons.items()
        )])
    lines.extend(["", "## Key insights", ""])
    for item in report.insights:
        sample = f" · Denominator {item.denominator}" if item.denominator is not None else ""
        lines.append(f"- {_md(item.statement)} **{item.confidence.value.title()} confidence** · "
                     f"{item.evidence_count} supporting postings{sample} · `{item.metric_id}`")
    lines.extend(["", "## Hiring recommendations", "", f"- Recommended title — {_md(report.recommended_title)}"])
    if report.recommended_title_reason:
        lines.append(f"  - {_md(report.recommended_title_reason)}")
    if report.salary_recommendation:
        band = report.salary_recommendation
        lines.append(f"- Indicative annual band — {band.currency} {band.lower:,.2f}–{band.upper:,.2f} "
                     f"from {band.sample_size} comparable postings")
    lines.append(f"- {_md(report.salary_recommendation_reason)}")
    if report.priority_skills:
        lines.append("- Priority skills — " + ", ".join(_md(item.skill) for item in report.priority_skills))
    lines.extend(f"- {_md(item)}" for item in report.recommendations)
    lines.extend([
        "", "## Hiring outlook", "",
        f"**{report.hiring_outlook.value}** · {report.hiring_outlook_confidence.value} confidence",
        _md(report.hiring_outlook_reason), "", "## Methodology and limitations", "",
        f"- Provenance — {quality.provenance.live} live, {quality.provenance.cached} cached, {quality.provenance.mock} mock",
        f"- {quality.possible_duplicates} potential duplicates and {quality.snippet_postings} description snippets",
    ])
    lines.extend(f"- {_md(item)}" for item in [*salary.assumptions, *notes.limitations])
    lines.extend(["", "## Run notes", "", f"- Run ID — {report.run_id} · Collection status `{notes.collection_status.value}`"])
    if notes.executed_search_summary:
        lines.append(f"- Executed search — {_md(notes.executed_search_summary)}")
    if quality.historical_possible_duplicates is not None:
        lines.append(f"- Original quality snapshot — {quality.historical_possible_duplicates} postings flagged as possible duplicates")
        lines.append(f"- Analysis review — {quality.analysis_duplicate_pairs} possible duplicate pairs and "
                     f"{quality.analysis_confirmed_duplicate_postings} additional confirmed duplicate rows. Evidence counts are preserved.")
    for label, request in (("Original request", notes.original_request), ("Resolved request", notes.resolved_request)):
        if request is not None:
            preferences = request.preferences.model_dump(mode="json", exclude_none=True)
            details = ", ".join(f"{key.replace('_', ' ')}={value}" for key, value in preferences.items() if value)
            lines.append(f"- {label} — {_md(request.role)} · {_md(request.location or 'Location omitted')}")
            if details or request.reporting_currency:
                lines.append(f"  - Preferences — {_md(details or 'None stated')} · Currency {request.reporting_currency or 'unspecified'}")
    for round_ in notes.clarification_history:
        answers = {answer.question_id: answer.answer for answer in round_.answers}
        for question in round_.questions:
            lines.append(f"- {_md(question.question)} — {_md(answers.get(question.id, 'No answer recorded'))}")
    if notes.original_plan:
        lines.append(f"- Original titles — {_md(', '.join(notes.original_plan.title_variants))}")
    lines.append(f"- Active titles — {_md(', '.join(plan.title_variants))} · Target {plan.target_posting_count}")
    for revision in notes.revisions:
        lines.append(
            f"- Plan revision — {_md(revision.reason)} · {_md(', '.join(revision.plan.title_variants))} "
            f"· {revision.plan.date_range.start} to {revision.plan.date_range.end} · Target {revision.plan.target_posting_count}"
        )
    counts = notes.collection
    lines.append(f"- Collected {counts.raw}, retained {counts.retained}, removed {counts.duplicates} duplicates "
                 f"and {counts.irrelevant} irrelevant postings")
    for attempt in notes.search_attempts:
        outcome = attempt.outcome
        reported = f", provider reported {outcome.reported_count} matches for this query" if outcome.reported_count is not None else ""
        lines.append(f"- Query {_md(attempt.query.keywords)} · {attempt.collected} records, {outcome.requests_used} requests, "
                     f"`{outcome.stop_reason.value}`{reported}"
                     + (f" · Lookback {attempt.query.max_days_old} days" if attempt.query.max_days_old else ""))
    if notes.search_attempts:
        lines.append("- Provider-reported match counts apply to individual queries and can overlap.")
    if notes.collection_failure:
        lines.append(f"- Collection failure — {_md(notes.collection_failure.message)}")
    lines.extend(f"- {_md(item)}" for item in [*notes.assumptions, *notes.warnings])
    return "\n".join(lines) + "\n"
