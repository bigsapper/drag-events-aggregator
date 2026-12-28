"""Claude vision extraction for drag racing event flyers."""

import base64
import time
from pathlib import Path

from ..core.secrets import get_anthropic_client
from .common import (
    VISION_MODEL,
    build_date_inference_instruction,
    build_store_events_tool,
    request_tool_input,
)

MAX_OUTPUT_TOKENS = 16000

SYSTEM_PROMPT = """You are an expert at reading drag racing event flyers. Extract all event information accurately.

A flyer may advertise one event or many (e.g. a season schedule or "two great events"):
- Return one entry for every event listed, including non-points races and finals
- Consecutive days of the same race are one event with a start and end date, not one event per day
- Separate dates in a series are separate events; never merge them into one date range
- Use the track shown for each event; it may differ from the flyer's main track
- Give each entry a title that makes sense on its own, including the series name but not the date
- Do not add race or event numbers that are not printed on the flyer
- Copy flyer-wide details (series, contact, etc.) to an entry only when they apply to it

Drag racing knowledge:
- Common event types: bracket racing, points races, test & tune, no-prep, grudge racing
- Common classes: Top Fuel, Funny Car, Pro Stock, Pro Mod, Top Sportsman, Top Dragster, Super Pro, Pro, Sportsman, Street, Jr Dragster, index classes (5.0, 5.90, 7.90, etc.)
- Tracks often list gates open time, registration time, and first round time separately
- Entry fees may be per class or per car; note exactly as written
- Dates on flyers are often stylized - convert to YYYY-MM-DD format
- If the year is not shown, infer from context (upcoming events)
- State abbreviations are standard US postal codes

Set confidence based on image clarity and completeness of information visible.
Always include the confidence field as a number between 0 and 1."""

TOOL = build_store_events_tool("Store structured drag racing event data extracted from a flyer image.")


def _date_inference_instruction(today=None) -> str:
    return build_date_inference_instruction("a flyer", today)


def _media_type_for_path(path: Path) -> str:
    suffix = path.suffix.lower()
    media_type_map = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}
    return media_type_map.get(suffix, "image/jpeg")

def extract_events(image_path: str) -> list[dict]:
    """Send a flyer image to Claude and return every event found on it."""
    path = Path(image_path)
    image_bytes = path.read_bytes()
    b64 = base64.standard_b64encode(image_bytes).decode("utf-8")
    media_type = _media_type_for_path(path)

    result = request_tool_input(
        model=VISION_MODEL,
        max_tokens=MAX_OUTPUT_TOKENS,
        system=SYSTEM_PROMPT,
        tool=TOOL,
        get_client=get_anthropic_client,
        sleep=time.sleep,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": media_type, "data": b64},
                    },
                    {
                        "type": "text",
                        "text": (
                            "Extract every drag racing event on this flyer. "
                            + _date_inference_instruction()
                        ),
                    },
                ],
            }
        ],
    )
    events = result["events"]
    if not events:
        raise ValueError(f"No events found on flyer: {path.name}")
    return events
