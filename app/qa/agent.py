"""Answer a question about sales calls: Claude plans, calls database tools, and returns a cited answer."""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo

import anthropic

from app.config import get_settings
from app.qa.context import render_date_context
from app.qa.prompts import ANSWER_SCHEMA, build_question_message, qa_system_prompt
from app.qa.tools import TOOL_DEFINITIONS, ToolContext, run_tool

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TURNS = 10


@dataclass
class Answer:
    text: str
    source_call_ids: list[int] = field(default_factory=list)
    model: str | None = None


@lru_cache
def _client() -> anthropic.Anthropic:
    key = get_settings().anthropic_api_key
    return anthropic.Anthropic(api_key=key.get_secret_value()) if key else anthropic.Anthropic()


def answer_question(
    ctx: ToolContext,
    question: str,
    thread_context: str = "",
    client: Any = None,
    today: datetime | None = None,
) -> Answer:
    settings = get_settings()
    client = client or _client()
    today = today or datetime.now(ZoneInfo(ctx.tz))
    messages: list[dict] = [
        {
            "role": "user",
            "content": build_question_message(question, render_date_context(today.date(), ctx.tz), thread_context),
        }
    ]

    for _ in range(MAX_TURNS):
        response = client.beta.messages.create(
            model=settings.qa_model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            cache_control={"type": "ephemeral"},
            system=qa_system_prompt(settings.airtable_enabled, settings.attribution_window_days),
            tools=TOOL_DEFINITIONS,
            output_config={
                "effort": settings.qa_effort,
                "format": {"type": "json_schema", "schema": ANSWER_SCHEMA},
            },
            messages=messages,
        )

        if response.stop_reason == "refusal":
            return Answer("Sorry, I can't help with that question.", model=response.model)
        if response.stop_reason == "max_tokens":
            return Answer("Sorry, that answer got too long. Try a narrower question.", model=response.model)

        tool_uses = [b for b in response.content if b.type == "tool_use"]
        if response.stop_reason == "tool_use" and tool_uses:
            # Pass the assistant turn back unchanged (it may contain thinking blocks), then all results at once.
            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in tool_uses:
                content, is_error = run_tool(ctx, block.name, block.input)
                log.info("tool %s %s -> %s", block.name, block.input, "error" if is_error else "ok")
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": content, "is_error": is_error}
                )
            messages.append({"role": "user", "content": results})
            continue

        return _parse_answer(response, ctx)

    return Answer("Sorry, I couldn't finish working that out. Try asking a more specific question.")


def _parse_answer(response: Any, ctx: ToolContext) -> Answer:
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        log.warning("Answer was not JSON: %r", text[:500])
        return Answer(text or "Sorry, something went wrong.", model=response.model)

    # Only cite calls the tools actually returned (and the asker may see); never trust IDs from the text alone.
    cited, seen = [], set()
    for call_id in data.get("source_call_ids", []):
        if call_id in ctx.seen_call_ids and call_id not in seen:
            cited.append(call_id)
            seen.add(call_id)
    return Answer(data.get("answer", "").strip(), cited, response.model)
