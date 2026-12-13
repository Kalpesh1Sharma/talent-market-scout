from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import unicodedata

from talent_market_scout.analysis_models import (
    CompensationAnalysis, DemandAnalysis, EvidenceQuality, ExchangeRate, RecencyWindow, SkillAnalysis,
)
from talent_market_scout.domain import (
    Confidence, EvidenceCounts, JobPosting, PostingCount, SalaryPeriod, SalarySource, SearchPlan,
)
from talent_market_scout.scope import seniority
from talent_market_scout.posting_identity import DuplicateIndex, posting_key

ANNUAL_MULTIPLIERS = {
    SalaryPeriod.YEAR: 1, SalaryPeriod.MONTH: 12, SalaryPeriod.WEEK: 52,
    SalaryPeriod.DAY: 260, SalaryPeriod.HOUR: 2080,
}
SALARY_ASSUMPTIONS = [
    "Use the midpoint of a disclosed two-sided range. Exclude one-sided ranges from normalized statistics.",
    "Annualize monthly ×12, weekly ×52, daily ×260 and hourly ×2,080. These are standard schedule assumptions.",
    "Use the latest supplied direct exchange rate dated within 30 days of the reference date. Rates are operator-supplied.",
    "Use linear interpolation at (n−1) × p for quartiles. Round reported amounts to two decimal places.",
]


def distribution(postings: list[JobPosting], label: Callable[[JobPosting], str | None]) -> list[PostingCount]:
    labels = {}
    counts: Counter[str] = Counter()
    for posting in postings:
        value = label(posting)
        if not value:
            continue
        display = " ".join(unicodedata.normalize("NFC", value).split())
        key = display.casefold()
        labels[key] = min(display, labels.get(key, display))
        counts[key] += 1
    return [
        PostingCount(label=labels[key], count=counts[key])
        for key in sorted(counts, key=lambda key: (-counts[key], key))
    ]


def _known_employer(posting: JobPosting) -> str | None:
    if not posting.employer or posting.employer.casefold().strip(" .") in {
        "confidential", "undisclosed", "not disclosed", "unknown", "n/a",
    }:
        return None
    return posting.employer


def analyze_demand(
    postings: list[JobPosting], plan: SearchPlan, reference: datetime, *, sampled_days: int | None = None,
) -> DemandAnalysis:
    reference = reference.astimezone(UTC)
    end = reference.date()
    dates = []
    missing = future = outside = 0
    for posting in postings:
        if posting.posted_at is None:
            missing += 1
        elif posting.recency_posted_at is None or posting.posted_at > reference:
            future += 1
        elif not plan.date_range.start <= posting.posted_at.date() <= plan.date_range.end:
            outside += 1
        else:
            dates.append(posting.posted_at.date())
    windows = []
    for days in (7, 14, 30):
        start = end - timedelta(days=days - 1)
        covers_window = plan.date_range.start <= start and end <= plan.date_range.end
        query_supported = sampled_days is None or days <= sampled_days
        count = sum(day >= start for day in dates) if covers_window and query_supported and (dates or not postings) else None
        windows.append(RecencyWindow(days=days, count=count))
    employers = distribution(postings, _known_employer)
    return DemandAnalysis(
        unique_postings=len(postings), valid_recency=len(dates), missing_dates=missing, future_dates=future,
        outside_search_window=outside, recency=windows, distinct_employers=len(employers),
        known_employer_postings=sum(item.count for item in employers), employers=employers,
        titles=distribution(postings, lambda posting: posting.title),
        seniority=distribution(postings, lambda posting: seniority(posting.title)),
        geography=distribution(postings, lambda posting: posting.location or (
            posting.location_hierarchy[-1] if posting.location_hierarchy else None
        )),
    )


def _quantile(values: list[Decimal], probability: Decimal) -> Decimal:
    rank = (len(values) - 1) * probability
    index = int(rank)
    lower = values[index]
    upper = values[min(index + 1, len(values) - 1)]
    return (lower + (upper - lower) * (rank - index)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def analyze_compensation(
    postings: list[JobPosting], reference: datetime, requested_currency: str | None,
    rates: list[ExchangeRate],
) -> CompensationAnalysis:
    disclosed = estimated = unknown = 0
    disclosed_postings = []
    exclusions: Counter[str] = Counter()
    candidates: list[tuple[JobPosting, str, Decimal]] = []
    for posting in postings:
        salary = posting.salary
        if salary is None or salary.source is SalarySource.UNKNOWN:
            unknown += 1
            exclusions["missing_or_unknown_source"] += 1
            continue
        if salary.source is SalarySource.ESTIMATED:
            estimated += 1
            exclusions["estimated"] += 1
            continue
        disclosed += 1
        disclosed_postings.append(posting)
        if salary.currency is None or salary.period is None:
            exclusions["missing_currency_or_period"] += 1
        elif salary.minimum is None or salary.maximum is None:
            exclusions["one_sided_bounds"] += 1
        else:
            midpoint = (salary.minimum + salary.maximum) / 2
            candidates.append((posting, salary.currency, midpoint * ANNUAL_MULTIPLIERS[salary.period]))

    currencies = Counter(currency for _, currency, _ in candidates)
    currency = requested_currency or min(currencies, key=lambda code: (-currencies[code], code), default=None)
    day = reference.astimezone(UTC).date()
    available_rates: dict[str, ExchangeRate] = {}
    for rate in sorted(rates, key=lambda rate: (rate.as_of, rate.source, rate.rate)):
        if rate.base != currency and rate.quote == currency and 0 <= (day - rate.as_of).days <= 30:
            available_rates[rate.base] = rate
    values = []
    rates_used: dict[str, ExchangeRate] = {}
    comparable_postings = []
    for posting, original_currency, annual in candidates:
        rate = available_rates.get(original_currency)
        if original_currency != currency:
            if rate is None:
                exclusions["currency_without_rate"] += 1
                continue
            annual *= rate.rate
        if annual < Decimal("0.005"):
            exclusions["below_reporting_precision"] += 1
            continue
        values.append(annual)
        comparable_postings.append(posting)
        if rate is not None:
            rates_used[original_currency] = rate
    values.sort()
    size = len(values)
    disclosed_levels = distribution(disclosed_postings, lambda item: seniority(item.title))
    comparable_levels = distribution(comparable_postings, lambda item: seniority(item.title))
    unknown_levels = disclosed - sum(level.count for level in disclosed_levels)
    bias = _seniority_bias(disclosed, disclosed_levels) or _seniority_bias(size, comparable_levels)
    return CompensationAnalysis(
        disclosed_count=disclosed, estimated_count=estimated, unknown_count=unknown,
        disclosure_rate=disclosed / len(postings) if postings else None,
        comparable_count=size, currency=currency if size else None, period=SalaryPeriod.YEAR if size else None,
        median=_quantile(values, Decimal("0.5")) if size else None,
        p25=_quantile(values, Decimal("0.25")) if size > 1 else None,
        p75=_quantile(values, Decimal("0.75")) if size > 1 else None,
        exclusions=dict(sorted(exclusions.items())), rates_used=[rates_used[key] for key in sorted(rates_used)],
        seniority_bias_possible=bias, assumptions=SALARY_ASSUMPTIONS,
        disclosed_seniority=disclosed_levels, comparable_seniority=comparable_levels,
        disclosed_seniority_unknown=unknown_levels,
    )


def _seniority_bias(total: int, levels: list[PostingCount]) -> bool:
    return bool(total and (
        sum(level.count for level in levels) < total or (levels and levels[0].count / total >= 0.8)
    ))


def assess_quality(
    postings: list[JobPosting], reference: datetime, sufficient: bool | None, provider_failure: bool,
    historical_duplicates: int | None = None,
) -> EvidenceQuality:
    counts = Counter(posting.origin.value for posting in postings)
    duplicates = DuplicateIndex()
    confirmed = sum(duplicates.classify(posting) is not None for posting in postings)
    flagged = {key for pair in duplicates.possible_pairs for key in pair}
    flagged.update(posting_key(posting) for posting in postings if "possible_duplicate" in posting.quality_warnings)
    return EvidenceQuality(
        reference_at=reference.astimezone(UTC), provenance=EvidenceCounts(**counts),
        collection_sufficient=sufficient, provider_failure=provider_failure,
        possible_duplicates=len(flagged), historical_possible_duplicates=historical_duplicates,
        analysis_duplicate_pairs=len(duplicates.possible_pairs),
        analysis_confirmed_duplicate_postings=confirmed,
        description_postings=sum(bool((posting.description or "").strip()) for posting in postings),
        snippet_postings=sum(
            bool((posting.description or "").strip()) and (
                posting.provider == "adzuna" or "description_snippet" in posting.quality_warnings
            )
            for posting in postings
        ),
    )


def add_coverage(
    quality: EvidenceQuality, demand: DemandAnalysis, salary: CompensationAnalysis, skills: SkillAnalysis,
) -> EvidenceQuality:
    denominator = demand.unique_postings or 1
    recency = demand.valid_recency / denominator
    geography = sum(item.count for item in demand.geography) / denominator
    seniority_coverage = sum(item.count for item in demand.seniority) / denominator
    skill_coverage = skills.analyzed_postings / denominator
    comparable = salary.comparable_count / denominator
    complete = bool(
        quality.collection_sufficient and not quality.provider_failure
        and not quality.possible_duplicates and not quality.analysis_confirmed_duplicate_postings
    )
    return quality.model_copy(update={
        "recency_coverage": recency, "geography_coverage": geography, "seniority_coverage": seniority_coverage,
        "skill_coverage": skill_coverage, "salary_disclosure_coverage": salary.disclosure_rate or 0,
        "comparable_salary_coverage": comparable,
        "demand_confidence": _confidence(demand.unique_postings, recency, complete, 10, 30),
        "salary_confidence": _confidence(salary.comparable_count, comparable, complete and not salary.seniority_bias_possible, 5, 20),
        "skill_confidence": _skill_confidence(skills, skill_coverage, complete),
    })


def _confidence(size: int, coverage: float, complete: bool, medium: int, high: int) -> Confidence:
    if size >= high and coverage >= 0.8 and complete:
        return Confidence.HIGH
    if size >= medium and coverage >= 0.25:
        return Confidence.MEDIUM
    return Confidence.LOW


def _skill_confidence(skills: SkillAnalysis, coverage: float, complete: bool) -> Confidence:
    if skills.analyzed_postings >= 20 and coverage >= 0.9 and complete and not skills.failed_batches:
        return Confidence.HIGH
    if skills.analyzed_postings >= 10 and coverage >= 0.7:
        return Confidence.MEDIUM
    return Confidence.LOW
