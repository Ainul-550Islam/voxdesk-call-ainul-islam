"""Provider SDK/API capability detection; never equates configuration with connectivity."""
from __future__ import annotations

from dataclasses import dataclass, replace
from importlib import import_module, metadata
from inspect import Parameter, signature
from typing import Any, Callable

from app.providers.errors import ProviderCompatibilityError, ProviderDependencyMissingError


@dataclass(frozen=True)
class CapabilityReport:
    provider: str
    available: bool
    sdk_version: str | None
    capabilities: frozenset[str]
    reason: str | None = None
    configured: bool = False
    installed: bool = False
    capable: bool = False
    api_surface: str | None = None
    reachable: str = "not_checked"
    authenticated: str = "not_checked"

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "configured": self.configured,
            "installed": self.installed,
            "sdk_version": self.sdk_version,
            "capable": self.capable,
            "capabilities": sorted(self.capabilities),
            "api_surface": self.api_surface,
            "reachable": self.reachable,
            "authenticated": self.authenticated,
            "reason": self.reason,
        }


def _version(distribution: str) -> str | None:
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return None


# --------------------------------------------------------- import-free state --
#
# `capabilities_for` imports the provider's SDK to prove the API surface is
# real. That is exactly right when a call is about to start, and exactly wrong
# inside an HTTP request that only needs to render a configuration picker:
# several provider SDKs (``google.genai`` in particular) perform credential and
# metadata discovery while being imported, which blocks on a network timeout in
# any environment with no metadata service. A settings screen must never be
# able to hang on that, so the request path uses the import-free probe below
# and leaves the deep SDK-surface check to `capabilities_for`/`require_capability`,
# which run when a call is actually built.

#: Provider -> the pip distribution whose presence means "the SDK is installed".
#: Kept in step with the modules ``capabilities_for`` imports for each provider.
PROVIDER_DISTRIBUTIONS: dict[str, str] = {
    "deepgram": "deepgram-sdk",
    "elevenlabs": "pipecat-ai",
    "openai": "openai",
    "anthropic": "anthropic",
    "google": "google-genai",
}


@dataclass(frozen=True)
class DistributionState:
    """Import-free install/configure facts about one provider.

    Deliberately narrower than :class:`CapabilityReport`: it answers *is the
    SDK we need present, at what version, and is a key configured* — and it
    makes no claim at all about the SDK's API surface, because proving that
    requires importing the SDK.
    """

    provider: str
    distribution: str | None
    installed: bool
    sdk_version: str | None
    configured: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "distribution": self.distribution,
            "installed": self.installed,
            "sdk_version": self.sdk_version,
            "configured": self.configured,
            "runtime_probe": "not_performed",
        }


def distribution_state(provider: str) -> DistributionState:
    """Return install/configure state for ``provider`` **without importing it**.

    Reads distribution metadata from the installed-packages database and the
    credential presence from settings. It never calls ``import_module``, so it
    is safe to use from a request handler and cannot block on a provider SDK's
    import-time network discovery.
    """
    distribution = PROVIDER_DISTRIBUTIONS.get(provider)
    version = _version(distribution) if distribution else None
    return DistributionState(
        provider=provider,
        distribution=distribution,
        installed=version is not None,
        sdk_version=version,
        configured=_configuration(provider),
    )


def websocket_header_keyword(connect: Callable[..., Any] | None = None) -> str:
    """Return the supported custom-header keyword for the installed websockets API."""
    if connect is None:
        websocket_module = import_module("websockets")
        connect = websocket_module.connect
    try:
        parameters = signature(connect).parameters
    except (TypeError, ValueError) as exc:
        raise ProviderCompatibilityError("websockets connect signature cannot be inspected", provider="deepgram") from exc
    for name in ("additional_headers", "extra_headers"):
        if name in parameters:
            return name
    if any(parameter.kind is Parameter.VAR_KEYWORD for parameter in parameters.values()):
        version = _version("websockets")
        if version is not None:
            try:
                major = int(version.split(".", 1)[0])
            except ValueError as exc:
                raise ProviderCompatibilityError("websockets version is not recognized", provider="deepgram") from exc
            return "additional_headers" if major >= 14 else "extra_headers"
    raise ProviderCompatibilityError("websockets connect API has no supported custom-header parameter", provider="deepgram")


def _deepgram_surface() -> tuple[Any, Any]:
    sdk = import_module("deepgram")
    pipecat = import_module("pipecat.services.deepgram.stt")
    if not hasattr(sdk, "LiveOptions") or not hasattr(pipecat, "DeepgramSTTService"):
        raise AttributeError("required Deepgram SDK/Pipecat symbols are missing")
    live_fields = getattr(sdk.LiveOptions, "__dataclass_fields__", {})
    required = {"encoding", "sample_rate", "language", "model", "interim_results"}
    if not required.issubset(live_fields):
        raise AttributeError("Deepgram LiveOptions fields do not satisfy the voice contract")
    if "live_options" not in signature(pipecat.DeepgramSTTService).parameters:
        raise AttributeError("Pipecat Deepgram service has no live_options parameter")
    websocket_header_keyword()
    return pipecat.DeepgramSTTService, sdk.LiveOptions


def detect_deepgram() -> CapabilityReport:
    version = _version("deepgram-sdk")
    try:
        if version is None:
            raise ImportError("deepgram-sdk is not installed")
        _deepgram_surface()
    except (ImportError, AttributeError, TypeError, ValueError, ProviderCompatibilityError) as exc:
        return CapabilityReport("deepgram", False, version, frozenset(), f"incompatible SDK surface: {type(exc).__name__}", installed=version is not None)
    return CapabilityReport("deepgram", True, version, frozenset({"streaming", "language_selection", "model_selection", "interim_results", "punctuation", "endpointing"}), installed=True, capable=True, api_surface="deepgram.LiveOptions + pipecat.services.deepgram.stt + websockets.connect")


def require_deepgram() -> tuple[Any, Any]:
    report = detect_deepgram()
    if not report.capable:
        if not report.installed:
            raise ProviderDependencyMissingError("Deepgram SDK/Pipecat STT dependency is unavailable", provider="deepgram")
        raise ProviderCompatibilityError("Installed Deepgram/Pipecat SDK does not expose the required streaming API", provider="deepgram")
    return _deepgram_surface()


def detect_provider(module: str, distribution: str, *, capabilities: set[str], required_symbol: str) -> CapabilityReport:
    version = _version(distribution)
    if version is None:
        return CapabilityReport(distribution, False, None, frozenset(), f"{distribution} is not installed")
    try:
        sdk = import_module(module)
        if not hasattr(sdk, required_symbol):
            raise AttributeError(f"required SDK symbol {required_symbol} is missing")
    except (ImportError, AttributeError, OSError, RuntimeError) as exc:
        return CapabilityReport(distribution, False, version, frozenset(), f"SDK surface unavailable: {type(exc).__name__}", installed=True)
    return CapabilityReport(distribution, True, version, frozenset(capabilities), installed=True, capable=True, api_surface=f"{module}.{required_symbol}")


def _configuration(provider: str) -> bool:
    from app.core.config import settings
    if provider == "deepgram":
        return bool((settings.deepgram_api_key or "").strip())
    if provider == "elevenlabs":
        return bool((settings.elevenlabs_api_key or "").strip())
    if provider in {"openai", "anthropic", "google"}:
        return bool((getattr(settings, f"{provider}_api_key", "") or "").strip())
    return False


def capabilities_for(provider: str) -> CapabilityReport:
    """Return separate configuration, installed-SDK, and API-capability states."""
    if provider == "deepgram":
        report = detect_deepgram()
    elif provider == "elevenlabs":
        version = _version("pipecat-ai")
        try:
            if version is None:
                raise ImportError("pipecat-ai is not installed")
            module = import_module("pipecat.services.elevenlabs.tts")
            symbol = "ElevenLabsTTSService"
            if not hasattr(module, symbol):
                raise AttributeError("Pipecat ElevenLabs TTS service is missing")
            report = CapabilityReport(provider, True, version, frozenset({"tts", "streaming", "voice_selection"}), installed=True, capable=True, api_surface="pipecat.services.elevenlabs.tts.ElevenLabsTTSService")
        except (ImportError, AttributeError, OSError, RuntimeError) as exc:
            report = CapabilityReport(provider, False, version, frozenset(), f"SDK surface unavailable: {type(exc).__name__}", installed=version is not None)
    else:
        candidates = {
            "openai": ("openai", "openai", {"chat", "embeddings"}, "AsyncOpenAI"),
            "anthropic": ("anthropic", "anthropic", {"messages"}, "AsyncAnthropic"),
            "google": ("google.genai", "google-genai", {"generate_content"}, "Client"),
        }
        if provider not in candidates:
            report = CapabilityReport(provider, False, None, frozenset(), "provider is not registered")
        else:
            module, dist, caps, symbol = candidates[provider]
            report = detect_provider(module, dist, capabilities=caps, required_symbol=symbol)
    return replace(report, configured=_configuration(provider))


def capability_matrix() -> dict[str, dict[str, Any]]:
    """Return an import-free integration inventory without claiming API proof.

    Provider SDK imports are deferred to ``capabilities_for`` and the specific
    call-construction path that needs them. Importing SDKs in health/startup
    inventory can execute arbitrary provider initialization and may block on
    environment metadata discovery. This matrix therefore reports installed
    and configured facts only; ``capable=None`` means the SDK surface was not
    checked, while a missing SDK is known not to be capable in this process.
    Reachability and authentication are never probed here.
    """
    names = ("openai", "anthropic", "google", "deepgram", "elevenlabs")
    matrix: dict[str, dict[str, Any]] = {}
    for name in names:
        state = distribution_state(name)
        matrix[name] = {
            "provider": name,
            "configured": state.configured,
            "installed": state.installed,
            "sdk_version": state.sdk_version,
            "capable": None if state.installed else False,
            "capabilities": [],
            "api_surface": "not_checked",
            "reachable": "not_checked",
            "authenticated": "not_checked",
            "reason": (
                "SDK API surface was not imported or checked"
                if state.installed
                else "provider SDK distribution is not installed"
            ),
        }

    llm_names = ("openai", "anthropic", "google")
    llm_configured = any(matrix[name]["configured"] for name in llm_names)
    llm_installed = any(matrix[name]["installed"] for name in llm_names)
    matrix["llm"] = {
        "provider": "llm",
        "configured": llm_configured,
        "installed": llm_installed,
        "sdk_version": None,
        "capable": None if llm_installed else False,
        "capabilities": [],
        "api_surface": "not_checked",
        "reachable": "not_checked",
        "authenticated": "not_checked",
        "reason": (
            "provider SDK API surfaces were not imported or checked"
            if llm_installed
            else "no LLM SDK distribution is installed"
        ),
    }
    return matrix


def require_capability(provider: str, capability: str) -> CapabilityReport:
    report = capabilities_for(provider)
    if not report.installed:
        raise ProviderDependencyMissingError(f"{provider} SDK is unavailable", provider=provider)
    if not report.capable:
        raise ProviderCompatibilityError(f"{provider} does not expose the required API", provider=provider)
    if capability not in report.capabilities:
        raise ProviderCompatibilityError(f"{provider} does not expose {capability}", provider=provider)
    return report


# ------------------------------------------------- real pipecat service classes ---

def load_service_class(
    provider: str,
    module: str,
    symbol: str,
    *,
    required_module: str | None = None,
) -> type:
    """Import a real pipecat service class, or fail with a typed provider error.

    `require_deepgram` hand-rolls the same idea for one provider because the
    Deepgram adapter also needs `LiveOptions`. Every other provider only needs
    "the class exists and its vendor SDK imports", so this is the generic form.

    `required_module` names the *vendor* SDK that the pipecat module imports at
    module scope (pipecat's `azure` services import
    `azure.cognitiveservices.speech`, its `fish` services import `ormsgpack`).
    Checking it first turns an opaque ``Exception: Missing module`` raised from a
    module body into a message an operator can act on.
    """
    if required_module:
        try:
            import_module(required_module)
        except ImportError as exc:
            raise ProviderDependencyMissingError(
                f"{provider} needs the {required_module!r} package; install the "
                f"matching pipecat extra",
                provider=provider,
            ) from exc
    try:
        target = import_module(module)
    except ImportError as exc:
        raise ProviderDependencyMissingError(
            f"{provider} service module {module!r} is unavailable: {exc}",
            provider=provider,
        ) from exc
    service_class = getattr(target, symbol, None)
    if service_class is None:
        raise ProviderCompatibilityError(
            f"{module} does not expose {symbol}", provider=provider
        )
    return service_class


def pipecat_language(code: str | None):
    """Map a BCP-47 tag onto pipecat's `Language` enum.

    Several pipecat services type their `language` argument as `Language` rather
    than `str`, and pass it straight into the vendor SDK, so a bare string only
    works by accident. An unknown tag degrades to en-US: a bad locale must not be
    able to abort a live call.
    """
    from pipecat.transcriptions.language import Language

    raw = str(code or "").strip()
    if raw:
        for candidate in (
            raw,
            raw.replace("_", "-"),
            raw.split("-")[0],
            raw.split("-")[0].lower(),
        ):
            try:
                return Language(candidate)
            except ValueError:
                continue
    return Language.EN_US


def require_credentials_file(path: str, provider: str) -> str:
    """Return `path` if it is a readable file, else raise an actionable error.

    Google's services accept `credentials_path` and only fail when the SDK first
    touches it, producing a bare ``FileNotFoundError`` from inside a worker task
    during a live call. Check it where the operator can still fix the config.
    """
    from pathlib import Path as _Path

    if not path or not _Path(path).is_file():
        raise ProviderDependencyMissingError(
            f"{provider} credentials file {path!r} does not exist; set "
            "GOOGLE_CREDENTIALS_JSON to a service-account JSON file",
            provider=provider,
        )
    return path
