"""Inspect the local Adzuna request ledger without contacting the API."""

import argparse
import asyncio
import json

from pydantic import ValidationError

from talent_market_scout.settings import Settings
from talent_market_scout.storage import RequestLedger


async def _show(run_id: str | None, clear_rate_limit: bool) -> None:
    ledger = RequestLedger.from_settings(Settings())
    await ledger.initialize()
    if clear_rate_limit:
        await ledger.set_rate_limit(False)
    print(json.dumps((await ledger.status(run_id))._asdict(), indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", help="Show usage for this run as well as the account.")
    parser.add_argument("--clear-rate-limit", action="store_true", help="Clear the local 429 latch after checking the account.")
    args = parser.parse_args()
    try:
        asyncio.run(_show(args.run_id, args.clear_rate_limit))
    except ValidationError:
        parser.exit(2, "Invalid environment settings. See .env.example.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
