import json
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

PROJECT_DIR = Path(__file__).parent.parent
TEST_FLYERS_DIR = PROJECT_DIR / "tests" / "test-flyers"
SAMPLE_EVENT_ID = "11111111-1111-4111-8111-111111111111"


# ── Fixed clock ───────────────────────────────────────────────────────────────

class FixedDate(date):
    @classmethod
    def today(cls):
        return cls(2026, 4, 6)


@pytest.fixture(autouse=True)
def fixed_filter_date(monkeypatch):
    """Pin the past-event filter's clock so fixture dates never expire."""
    from drag_events.events import filters
    monkeypatch.setattr(filters, "date", FixedDate)


# ── Shared event data ─────────────────────────────────────────────────────────

@pytest.fixture
def sample_extracted():
    """Minimal extracted event dict as returned by Claude."""
    return {
        "title": "Spring Bracket Classic",
        "event_type": "bracket",
        "series": None,
        "track": {"name": "Texas Motorplex", "city": "Ennis", "state": "TX"},
        "dates": {"start": "2026-05-10", "end": None},
        "times": {"gates_open": "08:00", "registration_opens": "09:00", "race_start": "11:00"},
        "classes": ["Super Pro", "Pro"],
        "fees": {"entry": "$60/class", "spectator": "$15"},
        "contact": {"phone": "972-878-2641", "email": None, "website": None},
        "confidence": 0.92,
        "unclear_fields": [],
        "notes": None,
    }


@pytest.fixture
def sample_events(sample_extracted):
    """One existing event in the database."""
    return [
        {
            "id": SAMPLE_EVENT_ID,
            **sample_extracted,
            "flyers": [{"file": "flyer1.jpg", "phash": "aabbccdd00112233", "processed_at": "2026-01-01T00:00:00+00:00"}],
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
        }
    ]


# ── Claude API mocks ──────────────────────────────────────────────────────────

def _make_tool_response(tool_input: dict, tool_name: str = "store_event") -> MagicMock:
    block = MagicMock()
    block.type = "tool_use"
    block.name = tool_name
    block.input = tool_input
    response = MagicMock()
    response.content = [block]
    return response


@pytest.fixture
def mock_vision_client(sample_extracted):
    """Patch the Anthropic client used by extraction.image with a canned vision response."""
    client = MagicMock()
    client.messages.create.return_value = _make_tool_response({"events": [sample_extracted]}, "store_events")
    with patch("drag_events.extraction.image.get_anthropic_client", return_value=client):
        yield client.messages.create


@pytest.fixture
def mock_text_client(sample_extracted):
    """Patch the Anthropic client used by extraction.text with a canned text response."""
    client = MagicMock()
    client.messages.create.return_value = _make_tool_response(sample_extracted)
    with patch("drag_events.extraction.text.get_anthropic_client", return_value=client):
        yield client.messages.create


# ── File-system redirects ─────────────────────────────────────────────────────

@pytest.fixture
def tmp_events_file(tmp_path, monkeypatch):
    from drag_events.flyer_processing import pipeline as fp_pipeline
    path = tmp_path / "events.json"
    monkeypatch.setattr(fp_pipeline, "EVENTS_FILE", path)
    return path


@pytest.fixture
def tmp_crawl_state(tmp_path, monkeypatch):
    import drag_events.crawl.cli as crawl
    path = tmp_path / ".crawl_state.json"
    monkeypatch.setattr(crawl, "CRAWL_STATE", path)
    return path


@pytest.fixture
def tmp_flyers_dir(tmp_path, monkeypatch):
    import drag_events.crawl.cli as crawl
    flyers = tmp_path / "flyers"
    flyers.mkdir()
    monkeypatch.setattr(crawl, "FLYERS_DIR", flyers)
    return flyers


# ── Helpers ───────────────────────────────────────────────────────────────────

def make_1x1_png(path: Path) -> Path:
    """Write a minimal 1×1 white PNG to path and return it."""
    from PIL import Image
    img = Image.new("RGB", (1, 1), color=(255, 255, 255))
    img.save(path)
    return path


