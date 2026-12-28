"""Shared Claude extraction helpers for image and text event parsing."""

import time
from datetime import date, timedelta

from ..core.retry_utils import execute_with_retries
from ..core.secrets import get_anthropic_client
from ..event_validation.cli import validate_payload_against_schema
from .schema import EVENT_INPUT_SCHEMA

TOOL_NAME = "store_event"
CLAUDE_MAX_ATTEMPTS = 3
CLAUDE_RETRY_BASE_DELAY_SECONDS = 1.0
YEARLESS_DATE_MAX_AGE = timedelta(days=183)

VISION_MODEL = "claude-sonnet-4-6"
TEXT_MODEL = "claude-haiku-4-5-20251001"


def build_store_event_tool(description: str) -> dict:
    return {
        "name": TOOL_NAME,
        "description": description,
        "input_schema": EVENT_INPUT_SCHEMA,
    }


def build_date_inference_instruction(subject_noun: str, today: date | None = None) -> str:
    current_date = today or date.today()
    year = current_date.year
    instruction = (
        f"Today's date is {current_date.isoformat()}. "
        f"If {subject_noun} omits the year, default to {year} unless {subject_noun} clearly indicates a different year."
    )

    # Late in the year, a yearless "January 15" means next January. Recent dates stay
    # in the current year so stale flyers are still filtered out as past events.
    cutoff = current_date - YEARLESS_DATE_MAX_AGE
    if cutoff.year == year:
        instruction += (
            f" Exception: if the year is omitted and the start date would fall before {cutoff.isoformat()}, "
            f"use {year + 1} instead."
        )
    return instruction


def request_structured_event(
    *,
    model: str,
    max_tokens: int,
    tool: dict,
    get_client,
    sleep=time.sleep,
    messages: list[dict],
    system: str | None = None,
) -> dict:
    request_kwargs = {
        "model": model,
        "max_tokens": max_tokens,
        "tools": [tool],
        "tool_choice": {"type": "tool", "name": TOOL_NAME},
        "messages": messages,
    }
    if system is not None:
        request_kwargs["system"] = system

    response = execute_with_retries(
        lambda: get_client().messages.create(**request_kwargs),
        category="claude",
        max_attempts=CLAUDE_MAX_ATTEMPTS,
        base_delay_seconds=CLAUDE_RETRY_BASE_DELAY_SECONDS,
        sleep=sleep,
    )

    for block in response.content:
        if block.type == "tool_use" and block.name == TOOL_NAME:
            validate_payload_against_schema(block.input, EVENT_INPUT_SCHEMA)
            return block.input

    raise ValueError(f"Claude did not call {TOOL_NAME}")

