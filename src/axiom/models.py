"""The maintained provider seam. No custom message serializer or agent loop."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from axiom.config import Settings

if TYPE_CHECKING:
    from langchain_litellm import ChatLiteLLM


class MissingCredentialError(ValueError):
    """A requested live model has no configured credential."""


def build_model(
    settings: Settings, model_key: str | None = None, *, api_key: str | None = None
) -> ChatLiteLLM:
    """Construct an upstream model without invoking it or mutating global selection."""
    selected = settings.models[model_key or settings.default_model]
    credential = api_key if api_key is not None else os.environ.get(settings.api_key_env, "")
    if not credential.strip():
        raise MissingCredentialError(f"Set {settings.api_key_env} before requesting a live model.")
    from langchain_litellm import ChatLiteLLM

    return ChatLiteLLM(
        model=selected.model,
        api_base=settings.api_base,
        api_key=credential,
        streaming=True,
        model_kwargs={
            "thinking": {"type": selected.thinking},
            # LiteLLM consumes the ordinary effort field as a thinking toggle;
            # native extra_body preserves the actual provider effort setting.
            "extra_body": {"reasoning_effort": selected.reasoning_effort},
        },
    )
