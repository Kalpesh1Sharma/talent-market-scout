import re
import unicodedata
from datetime import date
from typing import Literal, Self

from pydantic import Field, model_validator

from talent_market_scout.domain import (
    ClarificationRound,
    DomainModel,
    HiringRequest,
    NonBlank,
    SearchLocation,
    SearchPlan,
)
from talent_market_scout.settings import Settings
from talent_market_scout.state import PlanEdits

COUNTRY_NAMES = {
    "at": ("austria",), "au": ("australia",), "be": ("belgium",), "br": ("brazil",),
    "ca": ("canada",), "ch": ("switzerland",), "de": ("germany", "deutschland"),
    "es": ("spain", "espana"), "fr": ("france",), "gb": ("united kingdom", "uk", "great britain"),
    "in": ("india",), "it": ("italy", "italia"), "mx": ("mexico",), "nl": ("netherlands",),
    "nz": ("new zealand",), "pl": ("poland", "polska"), "sg": ("singapore",),
    "us": ("united states", "united states of america", "usa", "u s", "u s a"),
    "za": ("south africa",),
}
_PLACE_ALIASES = {
    "bangalore": "bengaluru", "bombay": "mumbai", "calcutta": "kolkata",
    "new york city": "new york", "nyc": "new york", "bengaluru urban": "bengaluru",
    "tx": "texas",
}
_ROLE_ALIASES = {
    "back end": "backend", "front end": "frontend", "full stack": "fullstack",
    "software development engineer": "software engineer", "developer": "engineer",
    "business intelligence": "data", "bi analyst": "data analyst",
    "analytics analyst": "data analyst",
}
_SENIORITY = {
    "jr": "junior", "junior": "junior", "entry level": "junior",
    "mid level": "mid", "mid": "mid", "sr": "senior", "senior": "senior",
    "staff": "staff", "principal": "principal", "lead": "lead",
    "intern": "intern", "internship": "intern",
}
_GENERIC_ROLE = {"engineer", "analyst", "manager", "specialist", "consultant", "designer", "architect"}
_VAGUE_PLACES = {"", "any", "anywhere", "not sure", "open", "remote", "unspecified"}


def normalize(value: str) -> str:
    plain = "".join(
        char for char in unicodedata.normalize("NFKD", value.casefold())
        if not unicodedata.combining(char)
    )
    return " ".join(re.findall(r"[^\W_]+", plain))


def contains_phrase(text: str, phrase: str) -> bool:
    return f" {phrase} " in f" {text} "


def place_text(value: str) -> str:
    plain = normalize(value)
    for alias, canonical in _PLACE_ALIASES.items():
        plain = re.sub(rf"\b{alias}\b", canonical, plain)
    return plain


def role_text(value: str) -> str:
    plain = normalize(value)
    for alias, canonical in _ROLE_ALIASES.items():
        plain = re.sub(rf"\b{alias}\b", canonical, plain)
    return plain


def seniority(value: str) -> str | None:
    plain = normalize(value)
    return next((level for word, level in _SENIORITY.items() if contains_phrase(plain, word)), None)


def _seniority_levels(value: str) -> set[str]:
    plain = normalize(value)
    return {level for word, level in _SENIORITY.items() if contains_phrase(plain, word)}


def role_words(value: str) -> frozenset[str]:
    plain = role_text(value)
    for descriptor in _SENIORITY:
        plain = re.sub(rf"\b{descriptor}\b", "", plain)
    return frozenset(plain.split())


def covers_place(haystack: str, locality: str) -> bool:
    normalized = place_text(haystack)
    return all(contains_phrase(normalized, place_text(chunk)) for chunk in locality.split(",") if chunk.strip())


class QuestionDraft(DomainModel):
    question: NonBlank
    choices: list[NonBlank] = Field(default_factory=list, max_length=6)


class RequestAssessment(DomainModel):
    status: Literal["clear", "ambiguous"]
    reason: NonBlank
    role: NonBlank | None = None
    location: SearchLocation | None = None
    questions: list[QuestionDraft] = Field(default_factory=list, max_length=3)
    assumptions: list[NonBlank] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def check_status(self) -> Self:
        if self.status == "clear" and (self.role is None or self.location is None or self.questions):
            raise ValueError("A clear assessment requires a resolved role and market")
        if self.status == "ambiguous" and not self.questions:
            raise ValueError("An ambiguous assessment requires at least one question")
        return self


class ScopeValidationError(ValueError):
    def __init__(self, field_path: str, code: str, message: str) -> None:
        super().__init__(message)
        self.field_path = field_path
        self.code = code


def validate_assessment(
    assessment: RequestAssessment,
    request: HiringRequest,
    history: list[ClarificationRound],
    countries: frozenset[str],
) -> RequestAssessment:
    if assessment.status == "ambiguous":
        return assessment
    assert assessment.role is not None and assessment.location is not None
    scope = assessment.location
    if scope.country not in countries:
        raise ScopeValidationError("location.country", "unsupported_market", "The assessment selected an unsupported market")
    answers = [answer.answer for round_ in history for answer in round_.answers]
    allowed_role_words = role_words(" ".join([request.role, *answers]))
    resolved_words = role_words(assessment.role)
    if (
        not resolved_words or resolved_words <= _GENERIC_ROLE
        or not role_words(request.role) <= resolved_words <= allowed_role_words
    ):
        raise ScopeValidationError("role", "ungrounded_role", "The resolved role lacks a grounded specialization")
    original_levels = _seniority_levels(request.role)
    preference_levels = _seniority_levels(request.preferences.seniority or "")
    resolved_levels = _seniority_levels(assessment.role)
    if original_levels and preference_levels and original_levels != preference_levels:
        raise ScopeValidationError("role", "conflicting_seniority", "The role and preference specify different seniority")
    if original_levels and resolved_levels != original_levels:
        raise ScopeValidationError("role", "changed_seniority", "The assessment changed explicit seniority")
    if resolved_levels - (original_levels | preference_levels) and not any(
        normalize(answer) == normalize(assessment.role) for answer in answers
    ):
        raise ScopeValidationError("role", "ungrounded_seniority", "The assessment introduced an unrequested seniority")
    original_place = request.location or ""
    places = [original_place, *answers]
    country_names = COUNTRY_NAMES.get(scope.country, ())
    explicit_countries = {
        code for code, names in COUNTRY_NAMES.items()
        if any(contains_phrase(place_text(original), name) for original in places for name in names)
    }
    if explicit_countries and scope.country not in explicit_countries:
        raise ScopeValidationError("location.country", "changed_country", "The assessment changed the stated country")
    country_labels = (*country_names, scope.country)
    country_wide = {f"{prefix} {name}" for prefix in ("anywhere in", "nationwide in") for name in country_labels}
    qualifiers = [
        chunk for chunk in original_place.split(",")
        if place_text(chunk) not in {*country_labels, *country_wide, *_VAGUE_PLACES}
    ]
    original_locality = ", ".join(qualifiers)
    if scope.locality:
        if not covers_place(" ".join(places), scope.locality) or (
            original_locality and not covers_place(scope.locality, original_locality)
        ):
            raise ScopeValidationError("location.locality", "changed_locality", "The assessment changed the stated locality")
    elif original_locality:
        if not any(place_text(answer) in country_wide for answer in answers):
            raise ScopeValidationError("location.locality", "widened_locality", "A country-wide search would widen the stated locality")
    elif not any(place_text(place) in {*country_labels, *country_wide} for place in places):
        raise ScopeValidationError("location.country", "ungrounded_country", "A country-wide search must be grounded in the request or answers")
    return assessment


def validate_plan(
    plan: SearchPlan,
    request: HiringRequest,
    location: SearchLocation,
    today: date,
    settings: Settings,
) -> SearchPlan:
    if plan.location != location:
        raise ScopeValidationError("location", "changed_location", "The plan changed the resolved market")
    if plan.preferences != request.preferences:
        raise ScopeValidationError("preferences", "changed_preferences", "The plan changed the hiring preferences")
    if plan.primary_role != request.role:
        raise ScopeValidationError("primary_role", "changed_role", "The plan must preserve the primary role")
    if plan.rationale is None:
        raise ScopeValidationError("rationale", "missing_rationale", "The plan must include a rationale")
    window = (plan.date_range.end - plan.date_range.start).days + 1
    if plan.date_range.end > today or window > settings.scout_max_recency_days:
        raise ScopeValidationError("date_range", "date_window_limit", "The plan date window exceeds the configured bounds")
    if not 1 <= plan.target_posting_count <= settings.scout_target_postings:
        raise ScopeValidationError("target_posting_count", "target_limit", "The plan target exceeds the configured limit")
    if len(plan.title_variants) > min(settings.scout_max_queries, 6):
        raise ScopeValidationError("title_variants", "variant_limit", "The plan includes too many title variants")
    for index, variant in enumerate(plan.title_variants):
        validate_title_variant(variant, request, index)
    return plan


def validate_title_variant(variant: str, request: HiringRequest, index: int) -> None:
    path = f"title_variants.{index}"
    if not role_words(request.role) <= role_words(variant):
        raise ScopeValidationError(
            path, "unrelated_variant", "Title variants must preserve the role specialization",
        )
    requested_levels = _seniority_levels(request.preferences.seniority or "") or _seniority_levels(request.role)
    variant_levels = _seniority_levels(variant)
    if variant_levels and variant_levels != requested_levels:
        raise ScopeValidationError(path, "changed_seniority", "A title variant changed the seniority scope")


def apply_plan_edits(plan: SearchPlan, edits: PlanEdits) -> SearchPlan:
    return SearchPlan.model_validate(
        plan.model_dump() | edits.model_dump(exclude_none=True)
    )
