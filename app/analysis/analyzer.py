from functools import lru_cache

import anthropic
from pydantic import ValidationError

from app.analysis.prompts import SYSTEM_PROMPT, build_user_prompt
from app.analysis.schema import ANALYSIS_SCHEMA, AnalysisResult
from app.config import get_settings

# Server-side fallback: if a safety classifier declines the request, the API retries it on
# Anthropic's recommended fallback model instead of returning a refusal.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnalysisError(RuntimeError):
    pass


@lru_cache
def _client() -> anthropic.Anthropic:
    key = get_settings().anthropic_api_key
    return anthropic.Anthropic(api_key=key.get_secret_value()) if key else anthropic.Anthropic()


def analyze_call(metadata: dict[str, str], transcript: str) -> tuple[AnalysisResult, str]:
    """Analyze one call transcript. Returns the parsed result and the model that served it."""
    settings = get_settings()
    response = _client().beta.messages.create(
        model=settings.analysis_model,
        max_tokens=16000,
        betas=[FALLBACK_BETA],
        fallbacks="default",
        system=SYSTEM_PROMPT,
        output_config={
            "effort": settings.analysis_effort,
            "format": {"type": "json_schema", "schema": ANALYSIS_SCHEMA},
        },
        messages=[{"role": "user", "content": build_user_prompt(metadata, transcript)}],
    )

    if response.stop_reason == "refusal":
        raise AnalysisError(f"Model declined to analyze the call (request {response._request_id})")
    if response.stop_reason == "max_tokens":
        raise AnalysisError(f"Analysis output was truncated (request {response._request_id})")

    text = next((block.text for block in response.content if block.type == "text"), None)
    if text is None:
        raise AnalysisError(f"No text in analysis response (request {response._request_id})")
    try:
        return AnalysisResult.model_validate_json(text), response.model
    except ValidationError as exc:
        raise AnalysisError(f"Analysis did not match schema: {exc}") from exc
