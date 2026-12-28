"""Business logic for processing drag racing flyer images into structured event records."""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from ..core.logging_utils import get_logger
from ..core.paths import EVENTS_FILE
from ..events.dedup import (
    backfill_contact_from_catalog,
    backfill_track_from_catalog,
    build_track_with_id,
    compute_phash,
    find_same_event,
    is_duplicate_image,
    merge_events,
)
from ..events.filters import is_in_scope_event, is_past_event
from ..event_validation.cli import validate_events_payload
from ..extraction.image import extract_events

LOGGER = get_logger(__name__)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
OUTCOME_LABELS = {
    "new": "NEW",
    "merged": "UPDATED",
    "duplicate": "SKIPPED",
    "skipped": "SKIPPED",
}


def _normalize_contact_website(event: dict) -> dict:
    contact = event.get("contact")
    if not isinstance(contact, dict):
        return event

    website = contact.get("website")
    if not isinstance(website, str) or not website.strip():
        return event

    normalized = website.strip()
    parsed = urlparse(normalized)
    if not parsed.scheme and "." in normalized:
        normalized = f"https://{normalized}"

    contact["website"] = normalized
    return event


def load_events() -> list[dict]:
    if EVENTS_FILE.exists():
        return json.loads(EVENTS_FILE.read_text())
    return []


def save_events(events: list[dict]) -> None:
    validate_events_payload(events)
    EVENTS_FILE.write_text(json.dumps(events, indent=2))


def _replace_event(events: list[dict], event_id: str, updated_event: dict) -> None:
    idx = next(i for i, event in enumerate(events) if event["id"] == event_id)
    events[idx] = updated_event


def _build_flyer_entry(path: Path, phash: str, processed_at: str) -> dict:
    return {
        "file": path.name,
        "phash": phash,
        "processed_at": processed_at,
    }


def _should_skip_event(extracted: dict) -> bool:
    if not is_in_scope_event(extracted):
        LOGGER.info("  Out-of-scope event detected, skipping.")
        return True

    if is_past_event(extracted):
        LOGGER.info("  Past event detected, skipping.")
        return True

    return False


def _keep_fuller_listing(existing: dict, extracted: dict) -> dict:
    """Keep the existing headline details when a schedule lists only some of an event's days.

    Season schedules often abbreviate an event that has its own, more detailed flyer.
    """
    def date_range(event: dict) -> tuple[str, str]:
        dates = event["dates"]
        return dates["start"], dates.get("end") or dates["start"]

    old_start, old_end = date_range(existing)
    new_start, new_end = date_range(extracted)
    if (new_start, new_end) == (old_start, old_end) or new_start < old_start or new_end > old_end:
        return extracted

    kept = {
        field: existing[field]
        for field in ("title", "event_type", "series", "dates", "notes")
        if existing.get(field)
    }
    return {**extracted, **kept}


def _merge_existing_event(events: list[dict], same_event: dict, extracted: dict, flyer_entry: dict, processed_at: str) -> dict:
    LOGGER.info(f"  Same event detected ('{same_event.get('title', same_event['id'])}'), merging...")
    merged = merge_events(same_event, extracted, flyer_entry)
    merged["updated_at"] = processed_at
    _replace_event(events, same_event["id"], merged)
    return merged


def _build_new_event(extracted: dict, flyer_entry: dict, processed_at: str) -> dict:
    extracted["track"] = backfill_track_from_catalog(build_track_with_id(extracted.get("track") or {}))
    if extracted.get("contact") is not None:
        extracted["contact"] = backfill_contact_from_catalog(
            extracted["track"]["id"], extracted["contact"]
        )
    return {
        "id": str(uuid.uuid4()),
        **extracted,
        "flyers": [flyer_entry],
        "created_at": processed_at,
        "updated_at": processed_at,
    }


def process_flyer(image_path: str, events: list[dict]) -> list[tuple[str, dict]]:
    """Process one flyer. Returns an (outcome, event) pair for each event on it.

    All-or-nothing: if any event fails, `events` is left untouched. A partial save would
    store the flyer's hash, so a retry would skip it as a duplicate and lose the rest.
    """
    path = Path(image_path)
    LOGGER.info("  Computing image hash...")
    phash = compute_phash(image_path)

    existing = is_duplicate_image(phash, events)
    if existing:
        LOGGER.info(f"  Duplicate image detected (matches event: {existing.get('title', existing['id'])}), skipping API call.")
        return [("duplicate", existing)]

    LOGGER.info("  Calling Claude vision API...")
    extracted_events = extract_events(image_path)
    LOGGER.info(f"  Found {len(extracted_events)} event(s) on flyer.")

    processed_at = datetime.now(timezone.utc).isoformat()
    updated_events = list(events)
    # Events on the same flyer are distinct, so each may only match a different existing record.
    merge_candidates = list(events)
    results = []

    for extracted in extracted_events:
        extracted = _normalize_contact_website(extracted)
        if _should_skip_event(extracted):
            results.append(("skipped", extracted))
            continue

        flyer_entry = _build_flyer_entry(path, phash, processed_at)
        same_event = find_same_event(extracted, merge_candidates)
        if same_event:
            merge_candidates.remove(same_event)
            if len(extracted_events) > 1:
                extracted = _keep_fuller_listing(same_event, extracted)
            merged = _merge_existing_event(updated_events, same_event, extracted, flyer_entry, processed_at)
            results.append(("merged", merged))
        else:
            new_event = _build_new_event(extracted, flyer_entry, processed_at)
            updated_events.append(new_event)
            results.append(("new", new_event))

    validate_events_payload([event for outcome, event in results if outcome != "skipped"])
    events[:] = updated_events
    return results


def run_pipeline(paths: list[str]) -> dict[str, int]:
    """Collect and process flyer images at the given paths. Returns outcome counts."""
    images = collect_images(paths)
    counts = {"new": 0, "merged": 0, "duplicate": 0, "skipped": 0, "error": 0}
    if not images:
        return counts

    events = load_events()
    LOGGER.info(f"Loaded {len(events)} existing events.\n")

    for image_path in images:
        LOGGER.info(f"Processing: {image_path.name}")
        try:
            for outcome, event in process_flyer(str(image_path), events):
                counts[outcome] += 1
                label = OUTCOME_LABELS[outcome]
                title = event.get("title", event.get("id", "?"))
                date_start = event.get("dates", {}).get("start", "?")
                track = event.get("track", {}).get("name", "?")
                LOGGER.info(f"  [{label}] {title} - {track} - {date_start}")
            if "test-flyers" not in image_path.parts:
                image_path.unlink()
        except Exception as exc:
            LOGGER.error(f"  [ERROR] {exc}")
            counts["error"] += 1
        LOGGER.info("")

    save_events(events)

    LOGGER.info("-" * 50)
    LOGGER.info(f"Done. {len(events)} total events in database.")
    LOGGER.info(
        f"  {counts['new']} new  |  {counts['merged']} updated  |  {counts['duplicate']} duplicate  |  "
        f"{counts['skipped']} skipped  |  {counts['error']} errors"
    )
    return counts


def collect_images(paths: list[str]) -> list[Path]:
    images = []
    for candidate in paths:
        path = Path(candidate)
        if path.is_dir():
            for ext in IMAGE_EXTENSIONS:
                images.extend(path.rglob(f"*{ext}"))
                images.extend(path.rglob(f"*{ext.upper()}"))
        elif path.suffix.lower() in IMAGE_EXTENSIONS:
            images.append(path)
        else:
            LOGGER.warning(f"  Skipping {candidate} (not a supported image type)")
    return sorted(set(images))
