"""Tests for extract.py — Claude vision extraction."""

from datetime import date

import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from drag_events.extraction import image as extract
from tests.conftest import make_1x1_png


def test_extract_events_returns_list(tmp_path, mock_vision_client, sample_extracted):
    img = make_1x1_png(tmp_path / "flyer.png")
    result = extract.extract_events(str(img))
    assert len(result) == 1
    assert result[0]["title"] == sample_extracted["title"]


def test_extract_events_calls_messages_create(tmp_path, mock_vision_client):
    img = make_1x1_png(tmp_path / "flyer.png")
    extract.extract_events(str(img))
    assert mock_vision_client.call_count == 1


def test_extract_events_uses_sonnet_model(tmp_path, mock_vision_client):
    img = make_1x1_png(tmp_path / "flyer.png")
    extract.extract_events(str(img))
    call_kwargs = mock_vision_client.call_args[1]
    assert "sonnet" in call_kwargs["model"]


def test_extract_events_forces_tool_use(tmp_path, mock_vision_client):
    img = make_1x1_png(tmp_path / "flyer.png")
    extract.extract_events(str(img))
    call_kwargs = mock_vision_client.call_args[1]
    assert call_kwargs["tool_choice"] == {"type": "tool", "name": "store_events"}


def test_extract_events_includes_current_year_default_instruction(tmp_path, mock_vision_client):
    img = make_1x1_png(tmp_path / "flyer.png")
    with patch("drag_events.extraction.image._date_inference_instruction", return_value="Today's date is 2026-04-06. If a flyer omits the year, default to 2026 unless the flyer clearly indicates a different year."):
        extract.extract_events(str(img))
    messages = mock_vision_client.call_args[1]["messages"]
    text_block = messages[0]["content"][1]
    assert "default to 2026" in text_block["text"]


def test_date_inference_instruction_uses_supplied_date():
    text = extract._date_inference_instruction(date(2026, 4, 6))
    assert "Today's date is 2026-04-06." in text
    assert "default to 2026" in text
    assert "2027" not in text


def test_date_inference_instruction_rolls_old_dates_to_next_year_late_in_year():
    text = extract._date_inference_instruction(date(2026, 12, 28))
    assert "default to 2026" in text
    assert "before 2026-06-28, use 2027 instead" in text


def test_extract_events_jpeg_media_type(tmp_path, mock_vision_client):
    img = tmp_path / "flyer.jpg"
    make_1x1_png(img)  # content doesn't matter, extension does
    extract.extract_events(str(img))
    messages = mock_vision_client.call_args[1]["messages"]
    image_block = messages[0]["content"][0]
    assert image_block["source"]["media_type"] == "image/jpeg"


def test_extract_events_png_media_type(tmp_path, mock_vision_client):
    img = make_1x1_png(tmp_path / "flyer.png")
    extract.extract_events(str(img))
    messages = mock_vision_client.call_args[1]["messages"]
    image_block = messages[0]["content"][0]
    assert image_block["source"]["media_type"] == "image/png"


def test_extract_events_unknown_extension_defaults_jpeg(tmp_path, mock_vision_client):
    # .bmp is not in the media_type_map
    img = tmp_path / "flyer.bmp"
    make_1x1_png(img)
    extract.extract_events(str(img))
    messages = mock_vision_client.call_args[1]["messages"]
    image_block = messages[0]["content"][0]
    assert image_block["source"]["media_type"] == "image/jpeg"


def test_extract_events_raises_if_no_tool_call(tmp_path):
    img = make_1x1_png(tmp_path / "flyer.png")
    text_block = MagicMock()
    text_block.type = "text"
    mock_response = MagicMock()
    mock_response.content = [text_block]
    client = MagicMock()
    client.messages.create.return_value = mock_response
    with patch("drag_events.extraction.image.get_anthropic_client", return_value=client):
        with pytest.raises(ValueError, match="store_events"):
            extract.extract_events(str(img))


def test_extract_events_rejects_missing_confidence(tmp_path, sample_extracted):
    img = make_1x1_png(tmp_path / "flyer.png")
    invalid = dict(sample_extracted)
    invalid.pop("confidence")
    response = MagicMock()
    block = MagicMock()
    block.type = "tool_use"
    block.name = "store_events"
    block.input = {"events": [invalid]}
    response.content = [block]

    client = MagicMock()
    client.messages.create.return_value = response
    with patch("drag_events.extraction.image.get_anthropic_client", return_value=client):
        with pytest.raises(ValueError, match="confidence"):
            extract.extract_events(str(img))


def test_extract_events_retries_transient_claude_failure(tmp_path, sample_extracted):
    img = make_1x1_png(tmp_path / "flyer.png")
    response = MagicMock()
    block = MagicMock()
    block.type = "tool_use"
    block.name = "store_events"
    block.input = {"events": [sample_extracted]}
    response.content = [block]

    client = MagicMock()
    with patch("drag_events.extraction.image.get_anthropic_client", return_value=client), \
         patch.object(client.messages, "create", side_effect=[RuntimeError("timeout"), response]) as mock_create, \
         patch("drag_events.extraction.image.time.sleep") as mock_sleep:
        result = extract.extract_events(str(img))

    assert result[0]["title"] == sample_extracted["title"]
    assert mock_create.call_count == 2
    mock_sleep.assert_called_once_with(1.0)


def _set_tool_input(mock_create, events, stop_reason="tool_use"):
    mock_create.return_value.content[0].input = {"events": events}
    mock_create.return_value.stop_reason = stop_reason


def test_extract_events_returns_every_event(tmp_path, mock_vision_client, sample_extracted):
    img = make_1x1_png(tmp_path / "flyer.png")
    _set_tool_input(mock_vision_client, [sample_extracted, {**sample_extracted, "title": "Fall Classic"}])
    assert [e["title"] for e in extract.extract_events(str(img))] == ["Spring Bracket Classic", "Fall Classic"]


def test_extract_events_rejects_truncated_response(tmp_path, mock_vision_client, sample_extracted):
    img = make_1x1_png(tmp_path / "flyer.png")
    _set_tool_input(mock_vision_client, [sample_extracted], stop_reason="max_tokens")
    with pytest.raises(ValueError, match="cut off"):
        extract.extract_events(str(img))


def test_extract_events_rejects_empty_result(tmp_path, mock_vision_client):
    img = make_1x1_png(tmp_path / "flyer.png")
    _set_tool_input(mock_vision_client, [])
    with pytest.raises(ValueError, match="No events found"):
        extract.extract_events(str(img))
