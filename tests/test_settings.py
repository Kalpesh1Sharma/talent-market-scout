from pathlib import Path

import pytest
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from pydantic import ValidationError

from talent_market_scout.llms import create_chat_models
from talent_market_scout.settings import Settings


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for key in (*Settings.model_fields, "GOOGLE_API_KEY"):
        monkeypatch.delenv(key.upper(), raising=False)


def test_loads_dotenv_and_prefers_process_environment(tmp_path, monkeypatch):
    env_file = tmp_path / "fixture.env"
    env_file.write_text(
        "ADZUNA_REQUEST_BUDGET=7\nADZUNA_APP_KEY=fixture-adzuna-key\n"
        "GOOGLE_API_KEY=fixture-google-key\nUNRELATED_SETTING=ignored\n",
        encoding="utf-8-sig",
    )
    monkeypatch.setenv("ADZUNA_REQUEST_BUDGET", "3")
    settings = Settings(_env_file=env_file)

    assert settings.adzuna_request_budget == 3
    assert settings.gemini_api_key.get_secret_value() == "fixture-google-key"
    assert settings.adzuna_app_key.get_secret_value() == "fixture-adzuna-key"
    for rendered in (repr(settings), settings.model_dump_json()):
        assert "fixture-adzuna-key" not in rendered
        assert "fixture-google-key" not in rendered


def test_example_loads_without_credentials():
    example = Path(__file__).resolve().parents[1] / ".env.example"
    settings = Settings(_env_file=example)
    assert settings.adzuna_request_budget == 25
    assert settings.adzuna_app_id is None
    assert settings.adzuna_app_key is None
    assert settings.gemini_api_key is None
    assert settings.groq_api_key is None


@pytest.mark.parametrize(
    ("key", "value"),
    [("ADZUNA_REQUEST_BUDGET", "-1"), ("ADZUNA_PAGE_SIZE", "0"), ("ADZUNA_TIMEOUT_SECONDS", "inf")],
)
def test_rejects_invalid_provider_configuration(monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("retries", [0, 2])
def test_constructs_both_chat_clients_without_invoking_them(monkeypatch, retries):
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-gemini-key")
    monkeypatch.setenv("GROQ_API_KEY", "fixture-groq-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test")
    monkeypatch.setenv("GROQ_MODEL", "groq-test")
    monkeypatch.setenv("LLM_MAX_RETRIES", str(retries))
    primary, fallback = create_chat_models(Settings(_env_file=None))

    assert isinstance(primary, ChatGoogleGenerativeAI)
    assert primary.model.removeprefix("models/") == "gemini-test"
    assert primary.max_retries == retries + 1
    assert isinstance(fallback, ChatGroq)
    assert fallback.model_name == "groq-test"
    assert fallback.max_retries == retries

    monkeypatch.delenv("GEMINI_API_KEY")
    assert isinstance(create_chat_models(Settings(_env_file=None))[0], ChatGroq)
    monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(ValueError, match="chat models"):
        create_chat_models(Settings(_env_file=None))
