import asyncio
import json
from collections.abc import Callable, Sequence
from typing import Literal, TypeVar

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from pydantic import BaseModel, ValidationError

from talent_market_scout.jobs.base import SearchQuery
from talent_market_scout.scope import ScopeValidationError
from talent_market_scout.settings import Settings
from talent_market_scout.state import DiagnosticCategory, FailureCode, ModelAttempt, ModelDiagnostic, ModelOutcome

ModelName = Literal["gemini", "groq"]
Operation = Literal["assessment", "planning", "select_tool"]
T = TypeVar("T")
Structured = TypeVar("Structured", bound=BaseModel)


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


class ModelExecutionError(RuntimeError):
    """No configured backend returned a usable reply."""

    def __init__(self, attempts: Sequence[ModelAttempt]) -> None:
        super().__init__("Configured models did not return a usable response.")
        outcomes = {attempt.outcome for attempt in attempts}
        if ModelOutcome.SEMANTIC_VALIDATION_FAILED in outcomes:
            self.code = FailureCode.SEMANTIC_VALIDATION_FAILED
        elif ModelOutcome.INVALID_RESPONSE in outcomes:
            self.code = FailureCode.INVALID_MODEL_RESPONSE
        else:
            self.code = FailureCode.MODEL_UNAVAILABLE


class RejectedModelReply(ValueError):
    """A valid structured reply had no usable content within scope."""

    def __init__(self, diagnostics: list[ModelDiagnostic]) -> None:
        super().__init__("Model response had no usable content.")
        self.diagnostics = diagnostics



class StructuredParseError(ValueError):
    """A structured response could not be decoded."""


def message_text(message: AIMessage) -> str:
    if isinstance(message.content, str):
        return message.content
    return "\n".join(
        item if isinstance(item, str) else item["text"]
        for item in message.content
        if isinstance(item, str) or (
            isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        )
    )


def _structured_value(value: object, schema: type[Structured]) -> Structured:
    if isinstance(value, dict) and "parsed" in value and "raw" in value:
        raw = value["raw"]
        if isinstance(raw, AIMessage) and not raw.tool_calls and not raw.invalid_tool_calls:
            text = message_text(raw).strip()
            if text:
                try:
                    payload = json.loads(text)
                except (json.JSONDecodeError, RecursionError) as error:
                    raise StructuredParseError("invalid_json") from error
                return schema.model_validate(payload)
        parsing_error = value.get("parsing_error")
        if value["parsed"] is not None and parsing_error is None:
            return schema.model_validate(value["parsed"])
        # Some LangChain parsers wrap Pydantic's error in an output-parser exception.
        error = parsing_error
        for _ in range(4):
            if isinstance(error, ValidationError):
                raise error
            if not isinstance(error, BaseException):
                break
            error = error.__cause__
        raise StructuredParseError("unreadable_structure")
    return schema.model_validate(value)


def _schema_fields(schema: dict) -> set[str]:
    fields = set(schema.get("properties", {}))
    for value in schema.values():
        if isinstance(value, dict):
            fields.update(_schema_fields(value))
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    fields.update(_schema_fields(item))
    return fields


def _invalid_reply(error: ValueError, operation: Operation, schema: type[BaseModel]) -> list[ModelDiagnostic]:
    if isinstance(error, RejectedModelReply):
        return error.diagnostics
    if isinstance(error, StructuredParseError):
        return [ModelDiagnostic(category=DiagnosticCategory.STRUCTURED_PARSE, code=str(error))]
    if isinstance(error, ScopeValidationError):
        return [ModelDiagnostic(
            category=DiagnosticCategory.SCOPE_VALIDATION, code=error.code, field_path=error.field_path,
        )]
    if isinstance(error, ValidationError):
        fields = _schema_fields(schema.model_json_schema())
        diagnostics = []
        for issue in error.errors(include_url=False, include_context=False, include_input=False)[:5]:
            # Extra keys are supplied by the model. Only schema-owned names can appear in paths.
            path = ".".join(
                str(part) if isinstance(part, int) or part in fields else "*"
                for part in issue["loc"][:6]
            )
            diagnostics.append(ModelDiagnostic(
                category=DiagnosticCategory.SCHEMA_VALIDATION, code=issue["type"], field_path=path or None,
            ))
        return diagnostics
    if operation == "select_tool":
        return [ModelDiagnostic(category=DiagnosticCategory.TOOL_VALIDATION, code="invalid_tool_call")]
    return [ModelDiagnostic(category=DiagnosticCategory.SCOPE_VALIDATION, code="scope_rejected")]


def _provider_error(error: Exception) -> tuple[ModelOutcome, int | None]:
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    if status is None and isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
    status = status if isinstance(status, int) and 100 <= status <= 599 else None
    if isinstance(error, (TimeoutError, httpx.TimeoutException)) or status in (408, 504):
        return ModelOutcome.TIMEOUT, status
    if status == 429:
        return ModelOutcome.RATE_LIMITED, status
    return ModelOutcome.PROVIDER_ERROR, status


class ModelRunner:
    def __init__(
        self, models: Sequence[tuple[ModelName, BaseChatModel]], *, timeout: float, retries: int
    ) -> None:
        self.models = tuple(models)
        self.timeout = timeout
        self.retries = retries

    @classmethod
    def from_settings(cls, settings: Settings) -> "ModelRunner":
        # Retries belong to this layer, where each attempt can be recorded.
        configured = create_chat_models(settings.model_copy(update={"llm_max_retries": 0}))
        models = [
            ("gemini" if isinstance(model, ChatGoogleGenerativeAI) else "groq", model)
            for model in configured
        ]
        return cls(models, timeout=settings.llm_timeout_seconds, retries=settings.llm_max_retries)

    async def _invoke(
        self,
        operation: Operation,
        messages: Sequence[BaseMessage],
        bind: Callable,
        validate: Callable[[object], T],
        trace: list[ModelAttempt],
        schema: type[BaseModel],
        accepted_diagnostics: Callable[[T], list[ModelDiagnostic]] | None = None,
    ) -> T:
        first_attempt = len(trace)
        for name, model in self.models:
            for _ in range(self.retries + 1):
                try:
                    async with asyncio.timeout(self.timeout):
                        reply = await bind(model).ainvoke(list(messages))
                except Exception as error:
                    outcome, status = _provider_error(error)
                    trace.append(ModelAttempt(
                        operation=operation, provider=name, outcome=outcome, http_status=status,
                        diagnostics=[ModelDiagnostic(category=DiagnosticCategory.PROVIDER, code=outcome.value)],
                    ))
                    if outcome in (ModelOutcome.TIMEOUT, ModelOutcome.RATE_LIMITED) or (
                        status is not None and status >= 500
                    ) or isinstance(error, httpx.TransportError):
                        continue
                    break
                try:
                    value = validate(reply)
                except ValueError as error:
                    diagnostics = _invalid_reply(error, operation, schema)
                    outcome = (
                        ModelOutcome.SEMANTIC_VALIDATION_FAILED
                        if any(issue.category is DiagnosticCategory.SCOPE_VALIDATION for issue in diagnostics)
                        else ModelOutcome.INVALID_RESPONSE
                    )
                    trace.append(ModelAttempt(
                        operation=operation, provider=name, outcome=outcome, diagnostics=diagnostics,
                    ))
                    break
                diagnostics = accepted_diagnostics(value) if accepted_diagnostics is not None else []
                outcome = ModelOutcome.PARTIAL_ACCEPTANCE if diagnostics else ModelOutcome.SUCCESS
                trace.append(ModelAttempt(operation=operation, provider=name, outcome=outcome, diagnostics=diagnostics))
                return value
        raise ModelExecutionError(trace[first_attempt:])

    async def structured(
        self,
        operation: Literal["assessment", "planning"],
        messages: Sequence[BaseMessage],
        schema: type[Structured],
        validate: Callable[[Structured], T],
        trace: list[ModelAttempt],
        *,
        accepted_diagnostics: Callable[[T], list[ModelDiagnostic]] | None = None,
    ) -> T:
        return await self._invoke(
            operation, messages, lambda model: model.with_structured_output(schema, include_raw=True),
            lambda reply: validate(_structured_value(reply, schema)), trace, schema, accepted_diagnostics,
        )

    async def select_tool(
        self,
        messages: Sequence[BaseMessage],
        tool: BaseTool,
        validate: Callable[[object], T],
        trace: list[ModelAttempt],
    ) -> T:
        return await self._invoke(
            "select_tool", messages, lambda model: model.bind_tools([tool]), validate, trace, SearchQuery,
        )
