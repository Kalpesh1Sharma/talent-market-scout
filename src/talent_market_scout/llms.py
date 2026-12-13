import asyncio
import json
import re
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

ModelName = Literal["gemini", "groq", "sandbox"]
Operation = Literal["assessment", "planning", "select_tool", "skills", "report"]
T = TypeVar("T")
Structured = TypeVar("Structured", bound=BaseModel)
PERMANENT_MODEL_FAILURES = {
    ModelOutcome.AUTHENTICATION, ModelOutcome.QUOTA_EXHAUSTED,
    ModelOutcome.UNSUPPORTED_SCHEMA, ModelOutcome.UNSUPPORTED_CONFIGURATION,
}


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
        elif outcomes & {ModelOutcome.INVALID_RESPONSE, ModelOutcome.RESPONSE_TRUNCATED}:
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
        if isinstance(raw, AIMessage) and any(
            str(raw.response_metadata.get(key, "")).casefold().rsplit(".", 1)[-1]
            in {"length", "max_tokens", "max_output_tokens"}
            for key in ("finish_reason", "normalized_finish_reason")
        ):
            raise StructuredParseError("response_truncated")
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


def _provider_error(error: Exception) -> tuple[ModelOutcome, int | None, str, bool]:
    status = None
    transport = timeout = False
    codes = set()
    messages = []
    cause: BaseException | None = error
    for _ in range(4):
        if cause is None:
            break
        response = getattr(cause, "response", None)
        for value in (getattr(cause, "status_code", None), getattr(cause, "code", None), getattr(response, "status_code", None)):
            if isinstance(value, int) and 100 <= value <= 599 and status is None:
                status = value
        transport |= isinstance(cause, httpx.TransportError) or type(cause).__name__ in {
            "APIConnectionError", "ConnectError", "ConnectionError", "RemoteProtocolError",
        }
        timeout |= isinstance(cause, (TimeoutError, httpx.TimeoutException)) or type(cause).__name__ in {
            "APITimeoutError", "ReadTimeout", "ConnectTimeout", "TimeoutException",
        }
        for value in (getattr(cause, "code", None), getattr(cause, "status", None)):
            if isinstance(value, str):
                codes.add(value.lower())
        body = getattr(cause, "body", None) or getattr(cause, "details", None)
        if isinstance(body, dict):
            entry = body.get("error", body)
            if isinstance(entry, dict):
                for key in ("code", "type"):
                    if isinstance(entry.get(key), str):
                        codes.add(entry[key].lower())
                if isinstance(entry.get("message"), str):
                    messages.append(entry["message"][:2000])
        # Examine only allowlisted signals. Never persist an exception message or body.
        messages.append(str(cause)[:2000])
        cause = cause.__cause__ or cause.__context__
    message = " ".join(messages).casefold()
    if status in (401, 403) or codes & {"invalid_api_key", "unauthenticated", "permission_denied"}:
        return ModelOutcome.AUTHENTICATION, status, "authentication_failed", False
    if codes & {"insufficient_quota", "quota_exhausted", "billing_hard_limit_reached", "account_quota_exceeded"}:
        return ModelOutcome.QUOTA_EXHAUSTED, status, "quota_exhausted", False
    if timeout or status in (408, 504):
        return ModelOutcome.TIMEOUT, status, "timeout", True
    if status == 429:
        return ModelOutcome.RATE_LIMITED, status, "rate_limited", True
    if codes & {"invalid_json_schema", "unsupported_schema"} or (status in (None, 400) and re.search(
        r"(?:invalid|unsupported) (?:json )?schema|schema.{0,80}not supported|response.format.{0,80}not supported", message,
    )):
        return ModelOutcome.UNSUPPORTED_SCHEMA, status, "unsupported_schema", False
    if status == 404 or codes & {
        "model_not_found", "model_decommissioned", "unsupported_model", "unsupported_parameter", "unsupported_value",
    }:
        return ModelOutcome.UNSUPPORTED_CONFIGURATION, status, "unsupported_configuration", False
    if codes & {"tool_use_failed", "json_validate_failed", "structured_output_validation_failed"}:
        return ModelOutcome.INVALID_RESPONSE, status, "provider_output_validation_failed", False
    if status == 413 or "context_length_exceeded" in codes:
        return ModelOutcome.PROVIDER_ERROR, status, "request_too_large", False
    if status == 400 and ("reduce the length" in message or type(error).__name__ == "GroqContextOverflowError"):
        return ModelOutcome.PROVIDER_ERROR, status, "request_too_large", False
    if transport:
        return ModelOutcome.PROVIDER_ERROR, status, "transport_error", True
    if isinstance(error, (TypeError, ValueError)) and status is None:
        return ModelOutcome.PROVIDER_ERROR, status, "adapter_error", False
    return ModelOutcome.PROVIDER_ERROR, status, "provider_error", status is not None and status >= 500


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
        *,
        disabled_providers: set[ModelName] | None = None,
        batch_id: str | None = None,
    ) -> T:
        first_attempt = len(trace)
        for name, model in self.models:
            for _ in range(self.retries + 1):
                if disabled_providers is not None and name in disabled_providers:
                    break
                try:
                    async with asyncio.timeout(self.timeout):
                        reply = await bind(model).ainvoke(list(messages))
                except Exception as error:
                    outcome, status, code, retryable = _provider_error(error)
                    trace.append(ModelAttempt(
                        operation=operation, provider=name, outcome=outcome, http_status=status, batch_id=batch_id,
                        diagnostics=[ModelDiagnostic(category=DiagnosticCategory.PROVIDER, code=code)],
                    ))
                    if disabled_providers is not None and (
                        outcome in PERMANENT_MODEL_FAILURES or (operation == "skills" and outcome is ModelOutcome.RATE_LIMITED)
                    ):
                        disabled_providers.add(name)
                    if retryable and (operation != "skills" or outcome is not ModelOutcome.RATE_LIMITED):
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
                    if any(issue.code == "response_truncated" for issue in diagnostics):
                        outcome = ModelOutcome.RESPONSE_TRUNCATED
                    trace.append(ModelAttempt(
                        operation=operation, provider=name, outcome=outcome, diagnostics=diagnostics, batch_id=batch_id,
                    ))
                    break
                diagnostics = accepted_diagnostics(value) if accepted_diagnostics is not None else []
                outcome = ModelOutcome.PARTIAL_ACCEPTANCE if diagnostics else ModelOutcome.SUCCESS
                trace.append(ModelAttempt(
                    operation=operation, provider=name, outcome=outcome, diagnostics=diagnostics, batch_id=batch_id,
                ))
                return value
        raise ModelExecutionError(trace[first_attempt:])

    async def structured(
        self,
        operation: Literal["assessment", "planning", "skills", "report"],
        messages: Sequence[BaseMessage],
        schema: type[Structured],
        validate: Callable[[Structured], T],
        trace: list[ModelAttempt],
        *,
        accepted_diagnostics: Callable[[T], list[ModelDiagnostic]] | None = None,
        output_tokens: int | None = None,
        disabled_providers: set[ModelName] | None = None,
        batch_id: str | None = None,
    ) -> T:
        def bind(model: BaseChatModel):
            if output_tokens is not None:
                if isinstance(model, ChatGoogleGenerativeAI):
                    model = model.model_copy(update={"max_output_tokens": output_tokens})
                if isinstance(model, ChatGroq):
                    return model.with_structured_output(schema, include_raw=True, max_completion_tokens=output_tokens)
            return model.with_structured_output(schema, include_raw=True)

        return await self._invoke(
            operation, messages, bind,
            lambda reply: validate(_structured_value(reply, schema)), trace, schema, accepted_diagnostics,
            disabled_providers=disabled_providers, batch_id=batch_id,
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
