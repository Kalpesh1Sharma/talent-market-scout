import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from urllib.parse import parse_qsl, urlsplit

from talent_market_scout.domain import JobPosting
from talent_market_scout.scope import contains_phrase, normalize, place_text
from talent_market_scout.state import DuplicateReason

PostingKey = tuple[str, str]
PostingContext = tuple[str, str, str, str]
PostingURL = tuple[str | None, int | None, str, tuple[tuple[str, str], ...], str]

_REQUISITION = re.compile(
    r"\b(?:requisition(?:\s+(?:id|number))?|req(?:uisition)?\s+id|"
    r"job\s+(?:id|reference(?:\s+number)?))\s*[:#]\s*([a-z0-9][a-z0-9-]{4,})\b",
    re.IGNORECASE,
)
_BOILERPLATE = (
    "equal opportunity", "reasonable accommodation", "privacy policy", "all qualified applicants",
    "diversity and inclusion", "recruitment agencies", "benefits package", "about our company",
)
_LISTING_FIELDS = {"id", "jobid", "job_id", "postingid", "reqid", "requisitionid", "vacancyid"}
_LISTING_SECTIONS = {"career", "careers", "job", "jobs", "position", "positions", "vacancy", "vacancies"}
_GENERIC_PATHS = {"all", "apply", "careers", "index", "jobs", "listing", "openings", "search"}


def posting_key(posting: JobPosting) -> PostingKey:
    return posting.provider, posting.posting_id


def _listing_url(posting: JobPosting) -> PostingURL | None:
    if posting.url is None:
        return None
    url = urlsplit(str(posting.url))
    query = tuple(sorted(
        (key, value) for key, value in parse_qsl(url.query, keep_blank_values=True)
        if not key.lower().startswith("utm_")
    ))
    path = url.path.rstrip("/")
    segments = path.strip("/").split("/")
    match = any(key.lower() in _LISTING_FIELDS and value for key, value in query)
    if len(segments) >= 2:
        match |= segments[-2].lower() in _LISTING_SECTIONS and segments[-1].lower() not in _GENERIC_PATHS
        match |= (
            any(segment.lower() in _LISTING_SECTIONS for segment in segments[:-1])
            and bool(re.fullmatch(r"[0-9]{5,}", segments[-1]))
        )
    if not match:
        return None
    return url.hostname, url.port, path, query, url.fragment


def _description_evidence(description: str) -> tuple[str | None, frozenset[tuple[str, ...]]]:
    requisitions = {
        token.casefold() for token in _REQUISITION.findall(description) if any(char.isdigit() for char in token)
    }
    requisition = next(iter(requisitions)) if len(requisitions) == 1 else None
    shingles = set()
    words = set()
    for sentence in re.split(r"\n+|(?<=[.!?])\s+", _REQUISITION.sub("", description)):
        normalized = normalize(sentence)
        if any(contains_phrase(normalized, boilerplate) for boilerplate in _BOILERPLATE):
            continue
        tokens = normalized.split()
        words.update(tokens)
        shingles.update(zip(tokens, tokens[1:], tokens[2:], tokens[3:]))
    # Short snippets and generic text provide little evidence of vacancy identity.
    return requisition, frozenset(shingles) if len(words) >= 24 else frozenset()


@dataclass(frozen=True)
class _Identity:
    key: PostingKey
    date: date
    url: PostingURL | None
    requisition: str | None
    shingles: frozenset[tuple[str, ...]]


def _compare(current: _Identity, previous: _Identity) -> tuple[DuplicateReason | None, bool]:
    days = abs((current.date - previous.date).days)
    if days > 7 or (current.requisition and previous.requisition and current.requisition != previous.requisition):
        return None, False
    if days == 0 and current.url is not None and current.url == previous.url:
        return DuplicateReason.POSTING_URL, False
    shared = len(current.shingles & previous.shingles)
    if shared < 15:
        return None, False
    if current.requisition is not None and current.requisition == previous.requisition:
        if shared / min(len(current.shingles), len(previous.shingles)) >= 0.80:
            return DuplicateReason.REQUISITION_ID, False
    return None, shared / len(current.shingles | previous.shingles) >= 0.75


class DuplicateIndex:
    """Track confirmed duplicates and potential matches in arrival order."""

    def __init__(self) -> None:
        self._seen: set[PostingKey] = set()
        self._by_context: dict[PostingContext, list[_Identity]] = defaultdict(list)
        self.possible_pairs: list[tuple[PostingKey, PostingKey]] = []

    def classify(self, posting: JobPosting) -> DuplicateReason | None:
        key = posting_key(posting)
        if key in self._seen:
            return DuplicateReason.PROVIDER_ID
        self._seen.add(key)
        if not posting.employer or not posting.location or posting.posted_at is None:
            return None

        requisition, shingles = _description_evidence(posting.description or "")
        identity = _Identity(key, posting.posted_at.date(), _listing_url(posting), requisition, shingles)
        context = (posting.country, normalize(posting.employer), normalize(posting.title), place_text(posting.location))
        candidates = self._by_context[context]
        possible = []
        for previous in candidates:
            reason, similar = _compare(identity, previous)
            if reason is not None:
                return reason
            if similar:
                possible.append((key, previous.key))
        candidates.append(identity)
        self.possible_pairs.extend(possible)
        return None
