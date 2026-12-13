from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import Field, StringConstraints, ValidationError

from talent_market_scout.domain import DomainModel
from talent_market_scout.reporting import verify_analysis
from talent_market_scout.state import MarketReport

_REPORT_LIMIT = 512 * 1024
_MANIFEST_LIMIT = 16 * 1024
_MANIFEST_NAME = "scout-demo-manifest.json"


class DemoDatasetError(RuntimeError):
    """The deployment's approved report files could not be initialized safely."""


class _ManifestEntry(DomainModel):
    file: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\.json$")]
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class _Manifest(DomainModel):
    reports: list[_ManifestEntry] = Field(max_length=12)


class DemoReportSummary(DomainModel):
    run_id: UUID
    role: str
    location: str
    generated_at: datetime
    versions: list[int]
    contains_mock_evidence: bool


def _read_file(path: Path, limit: int, label: str) -> bytes:
    try:
        if path.is_symlink() or not path.is_file():
            raise DemoDatasetError(f"{label} must be a regular file in the demonstration directory.")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        raise DemoDatasetError(f"{label} is unreadable.") from None
    if len(data) > limit:
        raise DemoDatasetError(f"{label} exceeds the size limit.")
    return data


class DemoCatalog:
    """Read-only snapshot of explicitly approved report exports, with no checkpoint dependency."""

    def __init__(self, reports: dict[UUID, dict[int, MarketReport]]):
        self.reports = reports

    @classmethod
    def load(cls, directory: Path | None) -> "DemoCatalog":
        reports: dict[UUID, dict[int, MarketReport]] = {}
        if directory is None:
            return cls(reports)
        raw = _read_file(directory / _MANIFEST_NAME, _MANIFEST_LIMIT, "The demonstration manifest")
        try:
            manifest = _Manifest.model_validate_json(raw)
        except ValidationError:
            raise DemoDatasetError("The demonstration manifest is invalid.") from None

        for index, entry in enumerate(manifest.reports, start=1):
            label = f"Demonstration report entry {index}"
            content = _read_file(directory / entry.file, _REPORT_LIMIT, label)
            if sha256(content).hexdigest() != entry.sha256:
                raise DemoDatasetError(f"{label} does not match its approved SHA-256 digest.")
            try:
                report = MarketReport.model_validate_json(content)
                run_id = UUID(report.run_id)
                verify_analysis(report.analysis)
            except (ValueError, RecursionError):
                raise DemoDatasetError(f"{label} is not a valid Scout report.") from None
            if report.analysis.skills.posting_outcomes or any(item.posting_ids for item in report.insights):
                raise DemoDatasetError(f"{label} contains per-posting trace data. Review and remove it from the public copy.")
            versions = reports.setdefault(run_id, {})
            if report.version in versions:
                raise DemoDatasetError(f"{label} duplicates a run and version.")
            versions[report.version] = report
        return cls(reports)

    def list_reports(self) -> list[DemoReportSummary]:
        summaries = []
        for run_id, versions in self.reports.items():
            report = versions[max(versions)]
            request = report.run_notes.resolved_request or report.run_notes.original_request
            location = report.search_plan.location
            summaries.append(DemoReportSummary(
                run_id=run_id,
                role=report.search_plan.primary_role or request.role,
                location=", ".join(part for part in (location.locality, location.country.upper()) if part),
                generated_at=report.generated_at,
                versions=sorted(versions, reverse=True),
                contains_mock_evidence=report.analysis.quality.provenance.mock > 0,
            ))
        return sorted(summaries, key=lambda item: (item.role.casefold(), str(item.run_id)))

    def get(self, run_id: UUID, version: int | None) -> MarketReport | None:
        versions = self.reports.get(run_id)
        if versions:
            return versions.get(max(versions) if version is None else version)
        return None
