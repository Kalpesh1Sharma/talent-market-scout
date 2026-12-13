"""Original, fictional postings shared by the catalogue and sandbox."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from talent_market_scout.domain import EvidenceOrigin, JobPosting, PostedSalary, SalaryPeriod, SalarySource

REFERENCE = datetime(2026, 12, 1, 12, tzinfo=UTC)
PROVIDER = "scout-fictional-fixtures"
type SkillAnnotations = dict[str, tuple[tuple[str, ...], tuple[str, ...]]]


def _posting(
    reference: datetime, key: str, role: str, country: str, employer: str, locality: str, age: int, assignment: str,
    required: tuple[str, ...], preferred: tuple[str, ...], salary: PostedSalary | None,
) -> JobPosting:
    description = f"Fictional assignment: {assignment}. " + " ".join([
        *(f"{name} is required for this assignment." for name in required),
        *(f"{name} is preferred for this assignment." for name in preferred),
    ])
    return JobPosting(
        provider=PROVIDER, posting_id=key, origin=EvidenceOrigin.MOCK, country=country, title=role,
        employer=employer, location=locality, posted_at=reference - timedelta(days=age),
        collected_at=reference, description=description, salary=salary,
    )


def bangalore(reference: datetime = REFERENCE) -> tuple[list[JobPosting], SkillAnnotations]:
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
        postings.append(_posting(reference, key, title, "in", employer, "Bangalore", (index * 7) % 30, assignment,
                                required, preferred, salary))
    return postings, mentions


def texas(reference: datetime = REFERENCE) -> tuple[list[JobPosting], SkillAnnotations]:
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
        postings.append(_posting(reference, key, "Mechanical Engineer", "us", employer, f"{city}, Texas", age, assignment,
                                required, preferred, salary))
    return postings, mentions
