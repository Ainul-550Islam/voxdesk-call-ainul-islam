"""Multi-provider LLM builders for OpenAI, Anthropic, Google, Groq, Azure, Bedrock & Custom OpenAI (Sub-Phase 2C)."""

from __future__ import annotations

from typing import Any

from app.agent.providers.registry import (
    ProviderNotConfigured,
    get_provider_credential,
    require_provider_configured,
)
from app.core.config import settings


class StructuredOutputError(ValueError):
    """The model returned something that does not satisfy the requested schema."""


#: Models worth routing a latency-sensitive turn to. Kept as data so the dashboards and the
#: model catalogue agree instead of each having their own list.
FAST_TIER_MODELS: frozenset[str] = frozenset(
    {
        "gpt-4o-mini",
        "gpt-4.1-mini",
        "claude-3-5-haiku-latest",
        "gemini-2.0-flash",
        "gemini-2.5-flash",
    }
)


def fast_tier(model_id: str) -> bool:
    return str(model_id or "").strip().lower() in FAST_TIER_MODELS


def structured_output_params(
    schema: dict[str, Any] | None,
    *,
    name: str = "agent_response",
    strict: bool = True,
) -> dict[str, Any]:
    """Build the `response_format` object for a JSON-schema constrained reply.

    Returns `{}` when no schema was configured, so callers can splat the result unconditionally.
    A schema without a `type` is refused here rather than sent: providers reject it, and a 400 at
    the first turn of a live call is the worst possible place to discover a typo.
    """
    if not schema:
        return {}
    if not isinstance(schema, dict) or not schema.get("type"):
        raise StructuredOutputError("a JSON schema needs a top-level 'type'")
    return {
        "type": "json_schema",
        "json_schema": {"name": name, "schema": schema, "strict": bool(strict)},
    }


def parse_structured_response(text: str, schema: dict[str, Any] | None) -> dict[str, Any]:
    """Parse and minimally validate a structured reply.

    Validation is deliberately *structural* (type, required keys) and not a full JSON-Schema
    implementation: the goal is to catch a model that ignored the schema, not to re-implement
    `jsonschema` in the audio path.
    """
    import json

    if not schema:
        raise StructuredOutputError("no schema configured")
    try:
        data = json.loads(text or "")
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(f"response was not JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise StructuredOutputError("response must be a JSON object")

    required = schema.get("required") or []
    missing = [key for key in required if key not in data]
    if missing:
        raise StructuredOutputError(f"missing required keys: {', '.join(sorted(missing))}")

    for key, spec in (schema.get("properties") or {}).items():
        if key not in data:
            continue
        declared = spec.get("type") if isinstance(spec, dict) else None
        checks = {
            "string": str,
            "number": (int, float),
            "integer": int,
            "boolean": bool,
            "object": dict,
            "array": list,
        }
        expected = checks.get(str(declared))
        value = data[key]
        if declared in {"number", "integer"} and isinstance(value, bool):
            raise StructuredOutputError(f"{key} should be {declared}")
        if expected is not None and not isinstance(value, expected):
            raise StructuredOutputError(f"{key} should be {declared}")
    return data


def _azure_llm_service():
    """``AzureLLMService``, loaded without the Azure *speech* SDK.

    ``import pipecat.services.azure.llm`` runs ``pipecat/services/azure/
    __init__.py`` first, and that imports ``.stt``, which needs the native
    ``azure-cognitiveservices-speech`` package — a dependency this deployment
    does not ship, because we only use Azure **OpenAI**. The ``llm`` module
    itself has no such dependency (it subclasses the OpenAI service with
    ``AsyncAzureOpenAI``), so it is loaded from its own file.

    Without this, choosing ``azure_openai`` failed at import time and the old
    code hid it behind a do-nothing object.
    """
    import importlib.util
    from pathlib import Path

    try:  # the ordinary path, when the speech SDK is installed
        from pipecat.services.azure.llm import AzureLLMService

        return AzureLLMService
    except Exception:
        pass

    import pipecat.services

    module_path = (
        Path(pipecat.services.__file__).parent / "azure" / "llm.py"
    )
    if not module_path.is_file():  # pragma: no cover - depends on the install
        raise ProviderNotConfigured(
            "the installed pipecat has no Azure OpenAI LLM service",
            provider="azure_openai",
            missing_env=("pipecat.services.azure",),
        )
    spec = importlib.util.spec_from_file_location(
        "voxdesk_azure_llm", module_path
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ProviderNotConfigured(
            "the installed pipecat has no Azure OpenAI LLM service",
            provider="azure_openai",
            missing_env=("pipecat.services.azure",),
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.AzureLLMService


def build_llm_provider(
    provider: str | None = None,
    *,
    model: str | None = None,
    temperature: float = 0.6,
    max_tokens: int = 300,
    cfg: Any = None,
    configured_settings: Any = settings,
) -> Any:
    """Build a Pipecat LLM service for the requested provider (Sub-Phase 2C)."""
    if cfg is not None:
        provider = provider or getattr(cfg, "llm_provider", "openai")
        model = model or getattr(cfg, "llm_model", None)
        temperature = float(getattr(cfg, "temperature", temperature))
        max_tokens = int(getattr(cfg, "max_tokens", max_tokens))

    spec = require_provider_configured(
        "llm", provider or "openai", configured_settings=configured_settings
    )
    resolved_model = model or spec.default_model

    if spec.provider == "openai":
        from pipecat.services.openai.llm import OpenAILLMService

        api_key = get_provider_credential(
            "OPENAI_API_KEY", "openai_api_key", configured_settings
        )
        svc = OpenAILLMService(
            api_key=api_key,
            model=resolved_model,
            params=OpenAILLMService.InputParams(
                temperature=temperature,
                max_tokens=max_tokens,
                frequency_penalty=0.3,
                presence_penalty=0.3,
            ),
        )
        setattr(svc, "provider", "openai")
        return svc

    if spec.provider == "anthropic":
        from pipecat.services.anthropic.llm import AnthropicLLMService

        api_key = get_provider_credential(
            "ANTHROPIC_API_KEY", "anthropic_api_key", configured_settings
        )
        svc = AnthropicLLMService(
            api_key=api_key,
            model=resolved_model,
            params=AnthropicLLMService.InputParams(
                temperature=temperature,
                max_tokens=max_tokens,
            ),
        )
        setattr(svc, "provider", "anthropic")
        return svc

    if spec.provider == "google":
        from pipecat.services.google.llm import GoogleLLMService

        api_key = get_provider_credential(
            "GOOGLE_API_KEY", "google_api_key", configured_settings
        )
        svc = GoogleLLMService(
            api_key=api_key,
            model=resolved_model,
            params=GoogleLLMService.InputParams(
                temperature=temperature,
                max_tokens=max_tokens,
            ),
        )
        setattr(svc, "provider", "google")
        return svc

    if spec.provider == "groq":
        from pipecat.services.openai.llm import OpenAILLMService

        api_key = get_provider_credential(
            "GROQ_API_KEY", "groq_api_key", configured_settings
        )
        svc = OpenAILLMService(
            api_key=api_key,
            base_url="https://api.groq.com/openai/v1",
            model=resolved_model,
            params=OpenAILLMService.InputParams(
                temperature=temperature,
                max_tokens=max_tokens,
            ),
        )
        setattr(svc, "provider", "groq")
        return svc

    if spec.provider == "azure_openai":
        api_key = get_provider_credential(
            "AZURE_OPENAI_API_KEY", "azure_openai_api_key", configured_settings
        )
        endpoint = get_provider_credential(
            "AZURE_OPENAI_ENDPOINT", "azure_openai_endpoint", configured_settings
        )
        # No fallback object here. The previous code caught every exception and
        # returned a `FrameProcessor` that forwarded frames without ever calling
        # a model, so an Azure misconfiguration produced a call that connected,
        # billed, and said nothing. A construction failure must fail the call.
        AzureLLMService = _azure_llm_service()

        svc = AzureLLMService(
            api_key=api_key,
            endpoint=endpoint,
            model=resolved_model,
            params=AzureLLMService.InputParams(
                temperature=temperature,
                max_tokens=max_tokens,
            ),
        )
        setattr(svc, "provider", "azure_openai")
        return svc

    if spec.provider == "bedrock":
        access_key = get_provider_credential(
            "AWS_ACCESS_KEY_ID", "aws_access_key_id", configured_settings
        )
        secret_key = get_provider_credential(
            "AWS_SECRET_ACCESS_KEY", "aws_secret_access_key", configured_settings
        )
        region = (
            get_provider_credential("AWS_REGION", "aws_region", configured_settings)
            or "us-east-1"
        )
        try:
            from pipecat.services.aws.llm import AWSBedrockLLMService
        except ImportError as exc:  # pragma: no cover - depends on the install
            raise ProviderNotConfigured(
                "the installed pipecat has no AWS Bedrock LLM service",
                provider="bedrock",
                missing_env=("pipecat.services.aws",),
            ) from exc

        svc = AWSBedrockLLMService(
            model=resolved_model,
            aws_access_key=access_key,
            aws_secret_key=secret_key,
            aws_region=region,
            params=AWSBedrockLLMService.InputParams(
                temperature=temperature,
                max_tokens=max_tokens,
            ),
        )
        setattr(svc, "provider", "bedrock")
        return svc

    # custom_openai
    from pipecat.services.openai.llm import OpenAILLMService

    api_key = get_provider_credential(
        "CUSTOM_OPENAI_API_KEY", "custom_openai_api_key", configured_settings
    )
    base_url = get_provider_credential(
        "CUSTOM_OPENAI_BASE_URL", "custom_openai_base_url", configured_settings
    )
    svc = OpenAILLMService(
        api_key=api_key,
        base_url=base_url,
        model=resolved_model,
        params=OpenAILLMService.InputParams(
            temperature=temperature,
            max_tokens=max_tokens,
        ),
    )
    setattr(svc, "provider", "custom_openai")
    return svc
