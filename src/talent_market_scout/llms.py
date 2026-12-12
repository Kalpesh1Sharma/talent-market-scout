from langchain_core.language_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq

from talent_market_scout.settings import Settings


def create_chat_models(settings: Settings) -> tuple[BaseChatModel, ...]:
    """Build configured chat models in priority order for node-specific tool binding."""
    models: list[BaseChatModel] = []
    if settings.gemini_api_key:
        models.append(
            ChatGoogleGenerativeAI(
                model=settings.gemini_model,
                api_key=settings.gemini_api_key,
                vertexai=False,
                timeout=settings.llm_timeout_seconds,
                # The Gemini SDK counts the initial attempt in this setting.
                max_retries=settings.llm_max_retries + 1,
            )
        )
    if settings.groq_api_key:
        models.append(
            ChatGroq(
                model=settings.groq_model,
                api_key=settings.groq_api_key,
                timeout=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
            )
        )
    if not models:
        raise ValueError("Set GEMINI_API_KEY (or GOOGLE_API_KEY) or GROQ_API_KEY to use chat models.")
    return tuple(models)
