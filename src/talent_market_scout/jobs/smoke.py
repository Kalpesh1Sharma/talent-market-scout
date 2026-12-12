"""Run an explicitly authorized, single-request Adzuna connectivity check."""

import argparse
import asyncio

from pydantic import ValidationError

from talent_market_scout.domain import SearchLocation
from talent_market_scout.jobs.adzuna import AdzunaProvider
from talent_market_scout.jobs.base import (
    JobsConfigurationError,
    SearchQuery,
    SearchStopReason,
    UnsupportedCountryError,
)
from talent_market_scout.settings import Settings


async def run_check(country: str, keywords: str, locality: str | None) -> int:
    try:
        query = SearchQuery(
            keywords=keywords,
            location=SearchLocation(country=country, locality=locality),
            limit=1,
        )
        settings = Settings()
        settings = settings.model_copy(
            update={
                "adzuna_request_budget": min(settings.adzuna_request_budget, 1),
                "adzuna_max_requests_per_search": 1,
            }
        )
        async with AdzunaProvider(settings, allow_live=True) as provider:
            result = await provider.search(query)
    except ValidationError:
        print("Invalid search arguments or environment settings.")
        return 2
    except (JobsConfigurationError, UnsupportedCountryError) as error:
        print(error)
        return 2

    print(
    	f"Adzuna: {result.stop_reason.value}. "
    	f"HTTP status: {result.http_status}. "
    	f"Requests attempted: {result.requests_used}. "
    	f"Valid postings: {len(result.postings)}. "
    	f"Invalid rows: {result.invalid_postings}."
    )
    if result.stop_reason is SearchStopReason.TARGET_REACHED:
        return 0
    if result.stop_reason is SearchStopReason.SOURCE_EXHAUSTED and not result.invalid_postings:
        return 0
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Authorize up to one live Adzuna request.")
    parser.add_argument("--country", default="gb", help="Adzuna market country code.")
    parser.add_argument("--keywords", default="software engineer")
    parser.add_argument("--where", help="Optional locality in the selected country.")
    args = parser.parse_args()
    if not args.live:
        parser.error("pass --live to authorize a request; no request was made")
    return asyncio.run(run_check(args.country, args.keywords, args.where))


if __name__ == "__main__":
    raise SystemExit(main())
