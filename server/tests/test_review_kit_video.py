"""A review kit carries a video: stored like a screenshot, served so a player can seek it."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from loregarden.services import review_kit
from loregarden.services.review_kit import ReviewKitError, ingest_review_kit, is_capture_id

TICKET = "0f0f0f0f-aaaa"
MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 200


def _attach(path: Path) -> str:
    content = ingest_review_kit(TICKET, {"review": {"screenshots": [{"path": str(path)}]}})
    return content["review"]["screenshots"][0]["capture_id"]


def test_a_video_is_stored_and_served_in_ranges(client: TestClient, tmp_path: Path):
    film = tmp_path / "win.mp4"
    film.write_bytes(MP4)
    capture_id = _attach(film)
    assert capture_id.endswith(".mp4")

    url = f"/api/review/captures/{TICKET}/{capture_id}"
    whole = client.get(url)
    assert (whole.status_code, whole.headers["content-type"]) == (200, "video/mp4")
    assert whole.content == MP4
    # A browser asks for a part to seek, and Safari plays nothing without it.
    part = client.get(url, headers={"Range": "bytes=4-11"})
    assert (part.status_code, part.content) == (206, b"ftypisom")


def test_a_video_over_the_cap_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(review_kit, "MAX_VIDEO_BYTES", len(MP4) - 1)
    film = tmp_path / "win.mp4"
    film.write_bytes(MP4)
    with pytest.raises(ReviewKitError, match="video .* is 212 bytes"):
        _attach(film)


@pytest.mark.parametrize("brand", [b"heic", b"qt  "])
def test_only_what_a_browser_plays_passes_for_a_video(tmp_path: Path, brand: bytes):
    other = tmp_path / "win.mp4"
    other.write_bytes(MP4.replace(b"isom", brand))
    with pytest.raises(ReviewKitError, match="is not a PNG"):
        _attach(other)


def test_a_video_is_never_taken_for_a_screenshot_record():
    assert is_capture_id(f"{'a' * 32}.mp4") is False
