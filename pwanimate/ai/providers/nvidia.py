"""
NVIDIA NIM LLM Provider for Pwanimate.

Implements generative LLM calls against NVIDIA's OpenAI-compatible
chat/completions REST API (integrate.api.nvidia.com) using direct HTTP
requests. Reuses the Groq transport — both are OpenAI-compatible — with
NVIDIA's endpoint, credentials and model defaults.
"""

from typing import Any, Dict, Optional

import requests
from django.conf import settings

from pwanimate.ai.gateway.types import LLMRequest
from pwanimate.ai.providers.groq import GroqLLMProvider

NVIDIA_CHAT_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
NVIDIA_DEFAULT_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
NVIDIA_DEFAULT_VISION_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"

# NIM reasoning models spend completion tokens on `reasoning_content`
# before emitting visible text; tiny budgets produce empty-content errors.
_REASONING_MODEL_MARKERS = ("nemotron", "reasoning", "r1", "thinking")


class NVIDIALLMProvider(GroqLLMProvider):
    """
    Direct REST provider for NVIDIA NIM models (build.nvidia.com catalog).
    """

    provider_name: str = "nvidia"
    chat_url: str = NVIDIA_CHAT_URL

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: Optional[str] = None,
        timeout: Optional[float] = None,
        connect_timeout: Optional[float] = None,
        session: Optional[requests.Session] = None,
    ):
        super().__init__(
            api_key=api_key if api_key is not None else getattr(settings, "PWANIMATE_NVIDIA_API_KEY", ""),
            model_name=model_name or getattr(settings, "PWANIMATE_NVIDIA_MODEL", NVIDIA_DEFAULT_MODEL),
            timeout=timeout,
            connect_timeout=connect_timeout,
            session=session,
        )

    @property
    def vision_models(self):
        """NIM vision-language models allowed to receive image attachments."""
        configured = str(
            getattr(settings, "PWANIMATE_NVIDIA_VISION_MODEL", NVIDIA_DEFAULT_VISION_MODEL) or ""
        ).strip()
        return {configured.lower()} if configured else set()

    def _build_payload(self, request: LLMRequest, model: str) -> Dict[str, Any]:
        payload = super()._build_payload(request, model)
        max_tokens = payload.get("max_tokens") or 0
        model_lower = model.lower()
        is_reasoning = any(marker in model_lower for marker in _REASONING_MODEL_MARKERS)
        if max_tokens <= 0:
            payload["max_tokens"] = 1500
        elif is_reasoning and max_tokens <= 1024:
            # Reasoning tokens count against max_tokens; give the model room
            # to finish thinking and still emit visible content.
            payload["max_tokens"] = 2048
        return payload
