"""The maintained provider seam. No custom message serializer or agent loop."""

from __future__ import annotations

from typing import TYPE_CHECKING

from axiom.config import Settings, resolve_api_key

if TYPE_CHECKING:
    from langchain_litellm import ChatLiteLLM


class MissingCredentialError(ValueError):
    """A requested live model has no configured credential."""


def build_model(
    settings: Settings, model_key: str | None = None, *, api_key: str | None = None
) -> ChatLiteLLM:
    """Construct an upstream model without invoking it or mutating global selection."""
    selected = settings.models[model_key or settings.default_model]
    if api_key is not None:
        credential, source = api_key, "EXPLICIT"
    else:
        credential, source = resolve_api_key(settings)
    if not credential.strip():
        raise MissingCredentialError(
            f"Set AXIOM_API_KEY or {settings.api_key_env} before requesting a live model."
        )
    from langchain_litellm import ChatLiteLLM

    return ChatLiteLLM(
        model=selected.model,
        api_base=settings.direct_api_base if source == "BYOK_LOCAL" else settings.api_base,
        api_key=credential,
        streaming=True,
        model_kwargs={
            "thinking": {"type": selected.thinking},
            # LiteLLM consumes the ordinary effort field as a thinking toggle;
            # native extra_body preserves the actual provider effort setting.
            "extra_body": {"reasoning_effort": selected.reasoning_effort},
        },
    )
