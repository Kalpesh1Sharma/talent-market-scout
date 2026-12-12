import httpx
import pytest

from talent_market_scout.api import app
from talent_market_scout.jobs import smoke


@pytest.mark.asyncio
async def test_health():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = await client.get("/health")
    assert result.status_code == 200
    assert result.json() == {"status": "ok"}


def test_smoke_refuses_to_run_without_explicit_flag(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["smoke"])
    with pytest.raises(SystemExit) as error:
        smoke.main()
    assert error.value.code == 2
    assert "no request was made" in capsys.readouterr().err
