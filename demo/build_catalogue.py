"""Build the public catalogue exclusively from original fictional fixtures.

Run from the checkout with `python demo/build_catalogue.py`. No provider,
model, environment configuration, or database is used.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from talent_market_scout.analysis_models import MarketAnalysis, SkillBatchResult, SkillEvidence, SkillRequirement
from talent_market_scout.domain import (
    ClarificationAnswer, ClarificationQuestion, ClarificationRound, DateRange, EvidenceOrigin, HiringRequest,
    JobPosting, PostedSalary, SalaryPeriod, SalarySource, SearchLocation, SearchPlan,
)
from talent_market_scout.market_analysis import add_coverage, analyze_compensation, analyze_demand, assess_quality
from talent_market_scout.reporting import build_report, evidence_metrics, fallback_selection, recommendation_options
from talent_market_scout.skills import aggregate_skills
from talent_market_scout.state import CollectionStats, MarketReport, ReportSource, RunMetadata, RunStatus, ScoutState

REFERENCE = datetime(2026, 12, 1, 12, tzinfo=UTC)
LABEL = "Synthetic demonstration. All postings, employers, and salary inputs are fictional. For demonstration only."
PROVIDER = "scout-fictional-fixtures"
BANGALORE_ID = "0d61e4dd-08af-4422-920b-aae23a661044"
TEXAS_ID = "0b051e29-02ce-4aee-bcd9-c523a063af36"


def measures(
    postings: list[JobPosting], plan: SearchPlan, reporting_currency: str,
    mentions: dict[str, tuple[tuple[str, ...], tuple[str, ...]]],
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


def posting(
    key: str, role: str, country: str, employer: str, locality: str, age: int, assignment: str,
    required: tuple[str, ...], preferred: tuple[str, ...], salary: PostedSalary | None,
) -> JobPosting:
    description = f"Fictional assignment: {assignment}. " + " ".join([
        *(f"{name} is required for this assignment." for name in required),
        *(f"{name} is preferred for this assignment." for name in preferred),
    ])
    return JobPosting(
        provider=PROVIDER, posting_id=key, origin=EvidenceOrigin.MOCK, country=country, title=role,
        employer=employer, location=locality, posted_at=REFERENCE - timedelta(days=age),
        collected_at=REFERENCE, description=description, salary=salary,
    )


def bangalore() -> tuple[list[JobPosting], dict]:
    employers = (
        "Lattice Orchard Analytics", "Metric Fern Studio", "Apricot Ledger Labs", "Monsoon Index Works",
        "Mosaic Kite Insights", "Cobalt Sift Research", "Copper Banyan Systems", "Tamarind Compass Data",
    )
    assignments = (
        "audit subscription cohorts", "reconcile freight exceptions", "monitor invoice aging",
        "classify warehouse returns", "review catalogue gaps", "model dispatch delays",
        "forecast clinic appointment slots", "profile renewal events", "measure packaging waste",
        "investigate missing telemetry", "evaluate store footfall", "measure payment retries",
        "track irrigation alerts", "audit energy baselines", "review grant disbursements",
        "profile onboarding funnels", "flag inconsistent service codes", "check capacity forecasts",
        "trace fulfilment timing", "test voucher attribution", "examine procurement lead times",
        "map ticket escalations", "compare returns cohorts", "review spare-parts availability",
    )
    postings = []
    mentions = {}
    for index, assignment in enumerate(assignments):
        key = f"in-{index + 1:02}"
        required = ("SQL", "Power BI") if index % 4 < 2 else ("SQL", "Excel") if index % 4 == 2 else ("Python",)
        preferred = ("Python",) if index % 4 < 3 else ("Tableau",)
        mentions[key] = (required, preferred)
        salary = None
        if index < 16:
            midpoint = Decimal(840_000 + index * 48_000)
            scale = 12 if index % 2 else 1
            salary = PostedSalary(
                minimum=(midpoint - 96_000) / scale, maximum=(midpoint + 96_000) / scale,
                currency="INR", period=SalaryPeriod.MONTH if scale == 12 else SalaryPeriod.YEAR,
                source=SalarySource.DISCLOSED,
            )
        title = "Data Analyst" if index < 15 else "Junior Data Analyst" if index < 20 else "Senior Data Analyst"
        employer = employers[(index % 10) % len(employers)]
        postings.append(posting(key, title, "in", employer, "Bangalore", (index * 7) % 30, assignment,
                                required, preferred, salary))
    return postings, mentions


def texas() -> tuple[list[JobPosting], dict]:
    rows = (
        ("Citrine Flywheel Works", "Austin", 1, "prototype a belt tensioner", ("SolidWorks", "GD&T"), ("FEA",)),
        ("Citrine Flywheel Works", "Austin", 5, "size a cooling manifold", ("SolidWorks",), ("FEA",)),
        ("Pecan Vector Fabrication", "Houston", 7, "redesign a lifting fixture", ("SolidWorks", "GD&T"), ()),
        ("Mesa Lantern Motion", "San Antonio", 9, "review fatigue on a pump bracket", ("FEA",), ("GD&T",)),
        ("Brushline Alloy Studio", "Dallas", 12, "qualify a bearing test rig", ("GD&T",), ("SolidWorks",)),
        ("Pecan Vector Fabrication", "Houston", 13, "prototype a valve housing", ("SolidWorks",), ()),
        ("Mesa Lantern Motion", "San Antonio", 16, "document a rotor endurance test", ("FEA",), ()),
        ("Arroyo Finch Mechanics", "Fort Worth", 19, "inspect a powder coating line", ("GD&T",), ("SolidWorks",)),
        ("Brushline Alloy Studio", "Dallas", 23, "redesign a material feed guide", ("SolidWorks",), ()),
        ("Arroyo Finch Mechanics", "Fort Worth", 27, "check a gantry deflection limit", ("FEA",), ("GD&T",)),
    )
    postings = []
    mentions = {}
    for index, (employer, city, age, assignment, required, preferred) in enumerate(rows):
        key = f"us-{index + 1:02}"
        mentions[key] = (required, preferred)
        salary = None
        if index == 0:
            salary = PostedSalary(minimum=Decimal(82_000), currency="USD", period=SalaryPeriod.YEAR,
                                  source=SalarySource.DISCLOSED)
        elif index == 2:
            salary = PostedSalary(minimum=Decimal(75_000), maximum=Decimal(99_000), currency="USD",
                                  period=SalaryPeriod.YEAR, source=SalarySource.ESTIMATED)
        postings.append(posting(key, "Mechanical Engineer", "us", employer, f"{city}, Texas", age, assignment,
                                required, preferred, salary))
    return postings, mentions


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
