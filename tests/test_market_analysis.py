from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from talent_market_scout.analysis_models import ExchangeRate, MarketAnalysis, SkillAnalysis
from talent_market_scout.domain import Confidence, DateRange, JobPosting, PostedSalary, SearchLocation, SearchPlan
from talent_market_scout.market_analysis import add_coverage, analyze_compensation, analyze_demand, assess_quality
from talent_market_scout.reporting import _outlook

REFERENCE = datetime(2026, 12, 13, 12, tzinfo=UTC)
PLAN = SearchPlan(
    primary_role="Data Analyst", title_variants=["Data Analyst"],
    location=SearchLocation(country="in", locality="Bengaluru"), target_posting_count=40,
    date_range=DateRange(start=date(2026, 11, 14), end=REFERENCE.date()),
)


def posting(index: int, **fields) -> JobPosting:
    data = {
        "posting_id": str(index), "provider": "fixture", "country": "in", "origin": "mock",
        "collected_at": REFERENCE, "posted_at": REFERENCE - timedelta(days=1), "title": "Data Analyst",
        "location": "Bengaluru", "description": "SQL required. PostgreSQL and Power BI are preferred.",
    }
    return JobPosting.model_validate(data | fields)


def disclosed(amount: int, *, currency="INR", period="year", maximum=None):
    return PostedSalary(
        minimum=amount, maximum=amount if maximum is None else maximum,
        currency=currency, period=period, source="disclosed",
    )


def test_demand_counts_utc_boundaries_and_normalizes_employers():
    evidence = [
        posting(1, posted_at=REFERENCE, employer="Acme Ltd"),
        posting(2, posted_at=datetime(2026, 12, 7, 0, tzinfo=UTC), employer=" acme   ltd "),
        posting(3, posted_at=datetime.fromisoformat("2026-12-07T05:29:59+05:30"), employer="Acme"),
        posting(4, posted_at=datetime(2026, 11, 30, 0, tzinfo=UTC), employer="Unknown"),
        posting(5, posted_at=datetime(2026, 11, 14, 0, tzinfo=UTC), employer=None),
        posting(6, posted_at=REFERENCE + timedelta(minutes=1), employer="Acme Ltd"),
        posting(7, posted_at=None, employer=None, title="Senior Data Analyst"),
        posting(8, posted_at=datetime(2026, 11, 13, 23, 59, tzinfo=UTC), employer=None),
    ]
    demand = analyze_demand(evidence, PLAN, REFERENCE)
    assert (demand.unique_postings, demand.valid_recency, demand.missing_dates, demand.future_dates, demand.outside_search_window) == (
        8, 5, 1, 1, 1,
    )
    assert [(window.days, window.count) for window in demand.recency] == [(7, 2), (14, 4), (30, 5)]
    assert demand.distinct_employers == 2 and demand.known_employer_postings == 4
    assert [(item.label, item.count) for item in demand.employers] == [("Acme Ltd", 3), ("Acme", 1)]
    assert demand.seniority[0].label == "senior"
    assert demand.geography[0].count == 8
    short = PLAN.model_copy(update={"date_range": DateRange(start=date(2026, 12, 6), end=REFERENCE.date())})
    assert [window.count for window in analyze_demand(evidence, short, REFERENCE).recency] == [2, None, None]
    assert [window.count for window in analyze_demand(evidence, PLAN, REFERENCE, sampled_days=14).recency] == [2, 4, None]


def test_salary_disclosure_quartiles_and_exclusions():
    evidence = [
        posting(1, salary=disclosed(30_000, maximum=50_000)),
        posting(2, salary=disclosed(50_000)),
        posting(3, salary=disclosed(60_000)),
        posting(4, salary=disclosed(100_000)),
        posting(5, salary=disclosed(60_000, currency="USD")),
        posting(6, salary=disclosed(50_000, period=None)),
        posting(7, salary=PostedSalary(minimum=50_000, currency="INR", period="year", source="disclosed")),
        posting(8, salary=PostedSalary(minimum=50_000, source="estimated")),
        posting(9),
    ]
    result = analyze_compensation(evidence, REFERENCE, "INR", [])
    assert (result.disclosed_count, result.estimated_count, result.unknown_count) == (7, 1, 1)
    assert result.disclosure_rate == pytest.approx(7 / 9)
    assert result.comparable_count == 4
    assert (result.p25, result.median, result.p75) == (Decimal("47500"), Decimal("55000"), Decimal("70000"))
    assert result.exclusions == {
        "currency_without_rate": 1, "estimated": 1, "missing_currency_or_period": 1,
        "missing_or_unknown_source": 1, "one_sided_bounds": 1,
    }
    assert result.seniority_bias_possible
    assert evidence[0].salary.minimum == Decimal("30000")


@pytest.mark.parametrize(
    ("period", "annual"),
    [("year", 100), ("month", 1200), ("week", 5200), ("day", 26000), ("hour", 208000)],
)
def test_annualization_and_one_observation_are_descriptive(period, annual):
    result = analyze_compensation([posting(1, salary=disclosed(100, period=period))], REFERENCE, None, [])
    assert result.median == Decimal(annual)
    assert result.p25 is result.p75 is None
    assert result.period == "year" and result.currency == "INR"


def test_explicit_exchange_rate_preserves_provenance_and_ignores_future_or_stale_rates():
    evidence = [posting(1, salary=disclosed(100, currency="USD")), posting(2, salary=disclosed(100, currency="EUR"))]
    valid = ExchangeRate(base="USD", quote="INR", rate=80, as_of=date(2026, 12, 12), source="Operator fixture")
    future = ExchangeRate(base="USD", quote="INR", rate=100, as_of=date(2026, 12, 14), source="Future fixture")
    stale = ExchangeRate(base="EUR", quote="INR", rate=90, as_of=date(2026, 10, 10), source="Stale fixture")
    result = analyze_compensation(evidence, REFERENCE, "INR", [future, stale, valid])
    assert result.median == Decimal("8000") and result.comparable_count == 1
    assert result.rates_used == [valid]
    assert result.exclusions == {"currency_without_rate": 1}
    empty = analyze_compensation([], REFERENCE, "INR", [valid])
    assert empty.disclosure_rate is empty.median is empty.currency is None


def test_confidence_reacts_to_sample_size_coverage_and_provider_failure():
    evidence = [posting(index, title=f"{'Senior' if index % 2 else 'Junior'} Data Analyst", salary=disclosed(60_000)) for index in range(30)]
    demand = analyze_demand(evidence, PLAN, REFERENCE)
    compensation = analyze_compensation(evidence, REFERENCE, "INR", [])
    skills = SkillAnalysis(total_postings=30, eligible_postings=30, analyzed_postings=30)
    quality = add_coverage(assess_quality(evidence, REFERENCE, True, False), demand, compensation, skills)
    assert quality.demand_confidence == quality.salary_confidence == quality.skill_confidence == Confidence.HIGH
    partial = add_coverage(assess_quality(evidence, REFERENCE, True, True), demand, compensation, skills)
    assert partial.demand_confidence is Confidence.MEDIUM
    low_skills = add_coverage(quality, demand, compensation, SkillAnalysis(
        total_postings=30, eligible_postings=30, analyzed_postings=4, failed_batches=["skills-0001"],
    ))
    assert low_skills.skill_confidence is Confidence.LOW


@pytest.mark.parametrize(
    ("employers", "recent", "three_requirements", "expected"),
    [(4, 2, 0, "Favourable"), (10, 10, 12, "Hard to fill"), (10, 10, 0, "Competitive")],
)
def test_outlook_uses_observed_posting_proxies(employers, recent, three_requirements, expected):
    evidence = [
        posting(
            index, employer=f"Employer {index % employers}",
            posted_at=REFERENCE - timedelta(days=1 if index < recent else 10),
        )
        for index in range(20)
    ]
    demand = analyze_demand(evidence, PLAN, REFERENCE)
    salary = analyze_compensation(evidence, REFERENCE, None, [])
    skills = SkillAnalysis(
        total_postings=20, eligible_postings=20, analyzed_postings=20,
        multi_requirement_postings=three_requirements,
    )
    quality = add_coverage(assess_quality(evidence, REFERENCE, True, False), demand, salary, skills)
    label, confidence, reason = _outlook(MarketAnalysis(demand=demand, compensation=salary, skills=skills, quality=quality))
    assert label == expected and confidence is Confidence.MEDIUM
    assert "Candidate supply and hiring difficulty were not measured" in reason
