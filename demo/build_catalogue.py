"""Build the public catalogue exclusively from original fictional fixtures.

Run from the checkout with `python demo/build_catalogue.py`. No provider,
model, environment configuration, or database is used.
"""

from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path

from talent_market_scout.analysis_models import MarketAnalysis, SkillBatchResult, SkillEvidence, SkillRequirement
from talent_market_scout.domain import (
    ClarificationAnswer, ClarificationQuestion, ClarificationRound, DateRange, HiringRequest,
    JobPosting, SearchLocation, SearchPlan,
)
from talent_market_scout.market_analysis import add_coverage, analyze_compensation, analyze_demand, assess_quality
from talent_market_scout.reporting import build_report, evidence_metrics, fallback_selection, recommendation_options
from talent_market_scout.skills import aggregate_skills
from talent_market_scout.state import CollectionStats, MarketReport, ReportSource, RunMetadata, RunStatus, ScoutState

from talent_market_scout.synthetic import REFERENCE, SkillAnnotations, bangalore, texas

LABEL = "Synthetic demonstration. All postings, employers, and salary inputs are fictional. For demonstration only."
BANGALORE_ID = "0d61e4dd-08af-4422-920b-aae23a661044"
TEXAS_ID = "0b051e29-02ce-4aee-bcd9-c523a063af36"


def measures(
    postings: list[JobPosting], plan: SearchPlan, reporting_currency: str,
    mentions: SkillAnnotations,
) -> MarketAnalysis:
    evidence = []
    for posting in postings:
        required, preferred = mentions[posting.posting_id]
        for requirement, names in ((SkillRequirement.REQUIRED, required), (SkillRequirement.PREFERRED, preferred)):
            for name in names:
                quote = f"{name} is {requirement.value} for this assignment."
                assert posting.description is not None and quote in posting.description
                evidence.append(SkillEvidence(
                    provider=posting.provider, posting_id=posting.posting_id, skill=name,
                    quote=quote, requirement=requirement,
                ))
    ids = [item.posting_id for item in postings]
    skills = aggregate_skills(postings, [SkillBatchResult(
        batch_id="fixture-annotations", submitted=len(ids), submitted_posting_ids=ids,
        analyzed_posting_ids=ids, evidence=evidence,
    )])
    demand = analyze_demand(postings, plan, REFERENCE)
    salary = analyze_compensation(postings, REFERENCE, reporting_currency, [])
    quality = assess_quality(postings, REFERENCE, len(postings) >= 12, False)
    return MarketAnalysis(
        demand=demand, compensation=salary, skills=skills.model_copy(update={"posting_outcomes": []}),
        quality=add_coverage(quality, demand, salary, skills), partial=False,
    )


def editions(*, ambiguous: bool) -> list[MarketReport]:
    role, locality, country, currency, run_id = (
        ("Mechanical Engineer", "Texas", "us", "USD", TEXAS_ID) if ambiguous else
        ("Data Analyst", "Bangalore", "in", "INR", BANGALORE_ID)
    )
    region = f"{locality}, {'USA' if ambiguous else 'India'}"
    resolved = HiringRequest(role=role, location=region, reporting_currency=currency)
    request = HiringRequest(role="Engineer", location=region, reporting_currency=currency) if ambiguous else resolved
    rounds = []
    if ambiguous:
        question = ClarificationQuestion(id="discipline", question="Which engineering discipline should be researched?",
                                         choices=["Mechanical Engineer", "Electrical Engineer", "Civil Engineer"])
        rounds.append(ClarificationRound(questions=[question], answers=[ClarificationAnswer(
            question_id=question.id, answer=role,
        )]))
    plan = SearchPlan(
        title_variants=[role], primary_role=role, location=SearchLocation(country=country, locality=locality),
        date_range=DateRange(start=(REFERENCE - timedelta(days=29)).date(), end=REFERENCE.date()),
        target_posting_count=24, rationale="Illustrative search scope for an authored set of fictional postings.",
    )
    postings, mentions = texas() if ambiguous else bangalore()
    analysis = measures(postings, plan, currency, mentions)
    status = RunStatus.PARTIAL if ambiguous else RunStatus.COLLECTION_COMPLETE
    state: ScoutState = {
        "request": request, "resolved_request": resolved, "clarification_history": rounds,
        "run": RunMetadata(run_id=run_id, started_at=REFERENCE, finished_at=REFERENCE, status=status),
        "analysis": analysis, "search_plan": plan, "original_plan": plan,
        "collection": CollectionStats(raw=len(postings), retained=len(postings)),
        "warnings": [LABEL], "assumptions": ["Skills were annotated from authored descriptions. No LLM or jobs provider was used."],
    }
    metrics = evidence_metrics(analysis)
    options = recommendation_options(analysis, plan)
    draft = fallback_selection(metrics, options)
    reports = []
    for version in range(1, 2 if ambiguous else 3):
        state.update(report_version=version, report_created_at=REFERENCE + timedelta(days=version - 1))
        if version == 2:
            draft = draft.model_copy(update={
                "summary_metrics": ["demand.retained", "compensation.median"],
                "insight_metrics": ["demand.retained", "demand.recency_7", "demand.employer_concentration",
                                    "compensation.median", "skills.1"],
            })
        report = build_report(state, draft, ReportSource.DETERMINISTIC_FALLBACK)
        report.executive_summary = [LABEL, *report.executive_summary[:2]]
        report.run_notes.limitations.append(LABEL)
        reports.append(report)
    return reports


def main() -> None:
    directory = Path(__file__).resolve().parent / "catalogue"
    directory.mkdir(exist_ok=True)
    manifest = []
    for prefix, ambiguous in (("bangalore-analyst", False), ("texas-mechanical", True)):
        for report in editions(ambiguous=ambiguous):
            filename = f"{prefix}-v{report.version}.json"
            payload = (report.model_dump_json(indent=2) + "\n").encode("utf-8")
            (directory / filename).write_bytes(payload)
            manifest.append({"file": filename, "sha256": sha256(payload).hexdigest()})
    (directory / "scout-demo-manifest.json").write_bytes((json.dumps({"reports": manifest}, indent=2) + "\n").encode())


if __name__ == "__main__":
    main()
