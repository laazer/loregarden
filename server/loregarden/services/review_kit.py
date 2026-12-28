"""What an agent hands a human reviewer: screenshots, links, and endpoint checks.

A human gate used to show its ticket's description and a "notes only" checklist,
so a reviewer had to find the build, the page, and the request on their own.
An agent that has just made the change knows all three. It attaches them as
`real_surface` evidence with a ``review`` block in ``content_json``:

    {"review": {
        "scene": "scenes/levels/sandbox/latch_3d.tscn",
        "steps": [{"action": "Walk to the enemy's left side and press C",
                   "expect": "You notice the rejection without reading any text",
                   "wrong_if": "It passes for a hit, or you missed it",
                   "judges": "clarity",
                   "why_person": "Tests prove the flash plays; only a player can say it reads"}],
        "screenshots": [{"path": "/tmp/shot.png", "caption": "Start view"}],
        "links": [{"url": "http://127.0.0.1:5173/work-items", "label": "Work items"}],
        "requests": [{"name": "List", "method": "GET", "path": "/api/tickets",
                      "expect_status": 200}]
    }}

``scene`` is what the reviewer runs: the review page's launch button otherwise
starts the build at its own start screen, which is rarely the scene the steps
and screenshots are about. ``steps`` is what they do once it runs: judgments
only, each saying which kind and why no agent can make it, and refused when it
states a fact a tool measures (`person_judgment`). A change that leaves a
person nothing to judge says so in ``nothing_to_judge`` instead. A kit with
``replaces_earlier`` hides every older kit on the ticket, for when those
pictures or steps describe a build that no longer exists.

Screenshots are copied into ``settings.review_captures_dir`` when attached and
the path is replaced by a capture id, so the review page serves only bytes the
control plane stored itself and never a path an agent named. An MP4 goes in the
same list and plays where a picture would show: a won playthrough is evidence
no still can give.
"""

from __future__ import annotations

import logging
import re
import shutil
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4

from loregarden.config import settings
from loregarden.models.domain import Artifact, ArtifactKind
from loregarden.services.path_resolve import collides, expand_path
from loregarden.services.person_judgment import PersonJudgment, fact_problem, reason_problem
from loregarden.services.review_launcher import is_scene_path
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The key inside an evidence artifact's ``content_json`` that holds the kit.
REVIEW_KEY = "review"
MAX_CAPTURE_BYTES = 10 * 1024 * 1024
MAX_VIDEO_BYTES = 50 * 1024 * 1024
MAX_SCREENSHOTS = 12
MAX_REQUESTS = 20
#: A reviewer works through these by hand; more is a test suite, not a review.
MAX_STEPS = 12
#: A kit that leaves the person nothing says what was checked instead, in words.
MIN_NOTHING_CHARS = 40

#: Leading bytes of each image type a browser renders, and its extension.
_IMAGE_SIGNATURES: tuple[tuple[bytes, str, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"GIF87a", "image/gif", ".gif"),
    (b"GIF89a", "image/gif", ".gif"),
)
_CAPTURE_ID = re.compile(r"^[0-9a-f]{32}\.(png|jpg|gif|webp)$")
_VIDEO_ID = re.compile(r"^[0-9a-f]{32}\.mp4$")
#: The brands of an ISO media file a browser plays as MP4. The box type alone
#: also names HEIC pictures and QuickTime movies, which not every browser opens.
_MP4_BRANDS = frozenset({b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1"})
_TICKET_ID = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def is_capture_id(value: str) -> bool:
    """Whether `value` is the id of a picture THIS store wrote, not a path on a machine.

    Pictures only: the readers below show or judge a still image. A kit's own
    list may also hold a video (`_VIDEO_ID`), which `capture_path` serves.

    Public because a second reader needs the same answer: the visual lane's
    record references captures by id and must refuse a path
    (`services.visual_qa_result`). Two copies of the pattern would be two
    answers to the same question, and the laxer one wins the day it drifts.
    """
    return bool(_CAPTURE_ID.match(value))


class ReviewKitError(ValueError):
    """The kit cannot be accepted; the message names what to fix."""


class CapturesCollisionError(ValueError):
    """`snapshot_captures` was asked to replace the live captures root itself.

    Its own class because the caller's line differs: nothing has been touched,
    so the phase REFUSES rather than reporting a failed copy, and must not then
    run its cleanup `rmtree` on a directory that is the live one.
    """


class CapturesVanishedError(ValueError):
    """The live captures root disappeared while its copy was being replaced.

    Not a refusal — the replace had already begun — and not a success either:
    the `else` arm that creates an empty `target` would otherwise report a
    snapshot of a source that no longer exists, which is how one `rmtree` on a
    case-folding volume returned exit 0 with every screenshot gone.
    """


class HttpMethod(StrEnum):
    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    PATCH = "PATCH"
    DELETE = "DELETE"


def _scene_or_blank(value: str) -> str:
    if value and not is_scene_path(value):
        raise ValueError("a scene must be a .tscn/.scn path inside the project")
    return value


class ReviewStep(BaseModel):
    """One thing the reviewer does, and the answer that means the change works."""

    model_config = ConfigDict(extra="forbid")

    action: str = Field(min_length=1)
    expect: str = Field(min_length=1)
    #: What a broken build would show instead, when that is not just "not that".
    wrong_if: str = ""
    #: Both are missing only on a kit stored before they were required.
    judges: PersonJudgment | None = None
    why_person: str = ""


class _ReviewStepIn(ReviewStep):
    """A step as an agent writes it: a judgment, with the reason it is a person's."""

    judges: PersonJudgment

    @field_validator("expect")
    @classmethod
    def _not_a_fact(cls, value: str) -> str:
        problem = fact_problem(value)
        if problem:
            raise ValueError(
                f"{problem}. Check it yourself (a test, a scripted run, a capture) and leave it "
                "out of the steps; if a judgment is left over, ask only for that"
            )
        return value

    @field_validator("why_person")
    @classmethod
    def _a_real_reason(cls, value: str) -> str:
        problem = reason_problem(value)
        if problem:
            raise ValueError(f"why_person: {problem}")
        return value.strip()

    @model_validator(mode="after")
    def _has_reason(self) -> _ReviewStepIn:
        if not self.why_person:
            raise ValueError("why_person is required: why no test or capture can answer this")
        return self


class ReviewScreenshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capture_id: str
    caption: str = ""
    #: The scene pictured, so the reviewer can open the same one.
    scene: str = ""


def _single_slash_path(value: str) -> str:
    # A path, never a URL: the base is an instance the reviewer picks, so an
    # agent cannot point the reviewer's click at a host of its choosing.
    if not value.startswith("/") or value.startswith("//"):
        raise ValueError("a path must start with a single '/'")
    return value


class ReviewLink(BaseModel):
    """A page to look at: a ``path`` on a running instance of the build, or a ``url``.

    Prefer ``path``. A URL names one port, and the instance on it is usually
    gone by the time a person reviews; the review page resolves a path against
    whichever instance of the build's branch is running then.
    """

    model_config = ConfigDict(extra="forbid")

    url: str = ""
    path: str = ""
    label: str = ""

    @field_validator("url")
    @classmethod
    def _http_only(cls, value: str) -> str:
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("a review link must be an http(s) URL")
        return value

    @field_validator("path")
    @classmethod
    def _relative(cls, value: str) -> str:
        return _single_slash_path(value) if value else value

    @model_validator(mode="after")
    def _exactly_one(self) -> ReviewLink:
        if bool(self.url) == bool(self.path):
            raise ValueError("a review link needs exactly one of `path` or `url`")
        return self


class ReviewRequest(BaseModel):
    """One endpoint call a reviewer can send from the review page."""

    model_config = ConfigDict(extra="forbid")

    name: str
    method: HttpMethod = HttpMethod.GET
    path: str
    body: str = ""
    expect_status: int | None = None

    @field_validator("path")
    @classmethod
    def _relative_path(cls, value: str) -> str:
        return _single_slash_path(value)


class _KitGuide(BaseModel):
    """The parts of a kit that say what to run and do, as written and as stored."""

    model_config = ConfigDict(extra="forbid")

    scene: str = ""
    steps: list[ReviewStep] = Field(default_factory=list, max_length=MAX_STEPS)
    #: Why this change leaves a person nothing to judge, and what answered it instead.
    nothing_to_judge: str = ""
    replaces_earlier: bool = False

    @field_validator("scene")
    @classmethod
    def _playable(cls, value: str) -> str:
        return _scene_or_blank(value)


class ReviewKit(_KitGuide):
    screenshots: list[ReviewScreenshot] = Field(default_factory=list)
    links: list[ReviewLink] = Field(default_factory=list)
    requests: list[ReviewRequest] = Field(default_factory=list)


class _ScreenshotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    caption: str = ""
    scene: str = ""

    @field_validator("scene")
    @classmethod
    def _playable(cls, value: str) -> str:
        return _scene_or_blank(value)


class _ReviewKitIn(_KitGuide):
    """The kit as an agent writes it: screenshots by path, not yet stored."""

    steps: list[_ReviewStepIn] = Field(default_factory=list, max_length=MAX_STEPS)
    screenshots: list[_ScreenshotIn] = Field(default_factory=list, max_length=MAX_SCREENSHOTS)
    links: list[ReviewLink] = Field(default_factory=list)
    requests: list[ReviewRequest] = Field(default_factory=list, max_length=MAX_REQUESTS)

    @field_validator("nothing_to_judge")
    @classmethod
    def _says_what_answered_it(cls, value: str) -> str:
        stripped = value.strip()
        if stripped and len(stripped) < MIN_NOTHING_CHARS:
            raise ValueError("nothing_to_judge must say what was checked and how, in a sentence")
        return stripped

    @model_validator(mode="after")
    def _steps_or_nothing(self) -> _ReviewKitIn:
        if self.steps and self.nothing_to_judge:
            raise ValueError("a kit has steps or nothing_to_judge, never both")
        return self


def captures_root() -> Path:
    return expand_path(settings.review_captures_dir, repo_root=settings.repo_root)


def snapshot_captures(target: Path) -> Path:
    """Copy every stored screenshot to ``target``, for a server on a database copy.

    The database names screenshots by id and the files live outside it, so a
    copied database without them shows a broken image for each one. ``target``
    is replaced, and exists (empty) when nothing has been captured, so that
    server never reads or writes the original's files.

    Replacing ``target`` is destructive, so a ``target`` that IS the live
    captures root — by identity or by containment, in either direction — is
    refused with ``CapturesCollisionError`` before anything is removed, and a
    replace that takes the source with it raises ``CapturesVanishedError``
    rather than returning an empty directory as a snapshot.
    """
    source = captures_root().resolve()
    resolved = target.resolve()
    # Two axes, both before the `rmtree`. CONTAINMENT, in both directions,
    # answers the overlaps identity cannot: `--into <repo>/data` makes `target`
    # the PARENT of the live root, two directories with two inodes, and must
    # keep refusing — it is the protection the description credits with hiding
    # the database hole. It also answers the plain equal case, so that keeps
    # its wording.
    if resolved.is_relative_to(source) or source.is_relative_to(resolved):
        raise CapturesCollisionError(
            f"refusing to replace {target}: it overlaps the live captures in {source}"
        )
    # IDENTITY, from the shared comparison every destructive site in the
    # sandbox snapshot uses, answers the overlaps containment cannot: a case
    # variant on APFS/HFS+, a symlink or a hardlinked directory spells the live
    # root under a second name, which `is_relative_to` reads as two unrelated
    # paths — so `rmtree` deleted the live root, `source.is_dir()` was then
    # False, and the `else` arm below recreated it empty and reported a
    # successful snapshot: exit 0, clean transcript, every screenshot gone.
    collision = collides(source, target)
    if collision is not None:
        live, typed = collision
        raise CapturesCollisionError(
            f"refusing to replace {typed}: it IS the live captures root {live}, the same "
            "directory under a second name"
        )
    had_source = source.is_dir()
    if target.exists():
        shutil.rmtree(target)
    if source.is_dir():
        shutil.copytree(source, target, symlinks=True)
    elif had_source:
        # The source was a directory a moment ago and is not one now, so the
        # removal above took it: the one corner the two checks leave open is a
        # target both nested under the live root and spelled differently. The
        # collision goes undetected there by design; reporting a successful
        # snapshot of it does not.
        raise CapturesVanishedError(
            f"the live review screenshots vanished while their copy was being replaced, so "
            f"there is nothing to snapshot: {source}"
        )
    else:
        target.mkdir(parents=True)
    return target


def _sniff_image(data: bytes) -> tuple[str, str]:
    for signature, mime, suffix in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return mime, suffix
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    raise ReviewKitError("is not a PNG, JPEG, GIF or WebP image")


def _is_mp4(source: Path) -> bool:
    with source.open("rb") as handle:
        head = handle.read(12)
    return head[4:8] == b"ftyp" and head[8:12] in _MP4_BRANDS


def _store_capture(ticket_id: str, source: Path) -> str:
    target_dir = captures_root() / ticket_id
    if source.is_file() and _is_mp4(source):
        return _store_video_file(target_dir, source)
    return store_image_file(target_dir, source)


def _store_video_file(target_dir: Path, source: Path) -> str:
    size = source.stat().st_size
    if size > MAX_VIDEO_BYTES:
        raise ReviewKitError(f"video {source} is {size} bytes; it must be 1..{MAX_VIDEO_BYTES}")
    capture_id = f"{uuid4().hex}.mp4"
    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target_dir / capture_id)
    return capture_id


def store_image_file(target_dir: Path, source: Path) -> str:
    """Copy one image into ``target_dir`` under a fresh capture id, and return the id.

    The one set of rules every capture store follows: the file must exist, be
    1..``MAX_CAPTURE_BYTES`` long and sniff as PNG, JPEG, GIF or WebP; its name
    is never kept. Raises ``ReviewKitError`` naming what to fix.
    """
    if not source.is_file():
        raise ReviewKitError(f"screenshot {source} does not exist or is not a file")
    size = source.stat().st_size
    if size == 0 or size > MAX_CAPTURE_BYTES:
        raise ReviewKitError(
            f"screenshot {source} is {size} bytes; it must be 1..{MAX_CAPTURE_BYTES}"
        )
    data = source.read_bytes()
    try:
        _mime, suffix = _sniff_image(data)
    except ReviewKitError as exc:
        raise ReviewKitError(f"screenshot {source} {exc}") from exc
    capture_id = f"{uuid4().hex}{suffix}"
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / capture_id).write_bytes(data)
    return capture_id


def ingest_review_kit(ticket_id: str, content: dict[str, Any]) -> dict[str, Any]:
    """``content`` with its ``review`` block validated and screenshots stored.

    Content without a ``review`` key is returned untouched. A malformed kit is
    refused whole (``ReviewKitError``) rather than stored half-read: evidence a
    reviewer cannot open is worse than an attach that told the agent why.
    """
    raw = content.get(REVIEW_KEY)
    if raw is None:
        return content
    try:
        incoming = _ReviewKitIn.model_validate(raw)
    except ValidationError as exc:
        raise ReviewKitError(f"content_json.review is malformed: {exc}") from exc
    stored: list[str] = []
    try:
        screenshots = [
            ReviewScreenshot(
                capture_id=_remember(stored, _store_capture(ticket_id, Path(item.path))),
                caption=item.caption,
                scene=item.scene or incoming.scene,
            )
            for item in incoming.screenshots
        ]
    except (ReviewKitError, OSError):
        _discard(ticket_id, stored)
        raise
    kit = ReviewKit(
        scene=incoming.scene,
        steps=[ReviewStep.model_validate(step.model_dump()) for step in incoming.steps],
        nothing_to_judge=incoming.nothing_to_judge,
        replaces_earlier=incoming.replaces_earlier,
        screenshots=screenshots,
        links=incoming.links,
        requests=incoming.requests,
    )
    return {**content, REVIEW_KEY: kit.model_dump(mode="json")}


def _remember(stored: list[str], capture_id: str) -> str:
    stored.append(capture_id)
    return capture_id


def _discard(ticket_id: str, capture_ids: list[str]) -> None:
    for capture_id in capture_ids:
        try:
            (captures_root() / ticket_id / capture_id).unlink()
        except FileNotFoundError:  # silent-ok: already gone is the goal of this cleanup
            pass


def capture_path(ticket_id: str, capture_id: str) -> Path | None:
    """The stored capture file, or None when the ids are malformed or it is absent."""
    if not _TICKET_ID.match(ticket_id):
        return None
    if not (_CAPTURE_ID.match(capture_id) or _VIDEO_ID.match(capture_id)):
        return None
    path = captures_root() / ticket_id / capture_id
    return path if path.is_file() else None


def capture_exists(ticket_id: str, capture_id: str) -> bool:
    """Whether the bytes behind ``capture_id`` are in ``ticket_id``'s store.

    Shape is not existence: `is_capture_id` says a string is spellable by this
    store, and only this says the store ever wrote it. Delegated to
    `capture_path` deliberately — that is the one function that knows the store
    is PER-TICKET, and a second `captures_root() / ...` expression here would
    drift from it the day the layout changes. It also inherits `capture_path`'s
    id regexes, so a traversal attempt is refused by shape before any path is
    built, which matters because callers pass ids straight from a record.
    """
    return capture_path(ticket_id, capture_id) is not None


def is_capture_owner_id(value: str) -> bool:
    """Whether `value` can name a capture directory: a ticket or chat session UUID.

    Checked before any path is built from it, so a traversal is refused by shape.
    """
    return bool(_TICKET_ID.match(value))


def capture_mime(capture_id: str) -> str:
    suffix = Path(capture_id).suffix
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".mp4": "video/mp4",
    }[suffix]


class TicketReviewKit(BaseModel):
    """Every kit attached to one ticket, merged, newest artifact first.

    ``scene`` and ``steps`` come whole from the newest kit that has them: two
    rounds' steps interleaved would describe neither build. ``nothing_to_judge``
    answers the same question as ``steps``, so the newest of either wins.
    """

    scene: str = ""
    steps: list[ReviewStep] = Field(default_factory=list)
    nothing_to_judge: str = ""
    screenshots: list[ReviewScreenshot] = Field(default_factory=list)
    links: list[ReviewLink] = Field(default_factory=list)
    requests: list[ReviewRequest] = Field(default_factory=list)
    #: Kits that no longer parse, by artifact id — shown, never dropped quietly.
    unreadable: list[str] = Field(default_factory=list)


def review_kits_for(session: Session, ticket_ids: list[str]) -> dict[str, TicketReviewKit]:
    """Merged review kits per ticket id, for the tickets that have any evidence."""
    if not ticket_ids:
        return {}
    rows = session.exec(
        select(Artifact)
        .where(col(Artifact.ticket_id).in_(ticket_ids), Artifact.kind == ArtifactKind.EVIDENCE)
        .order_by(col(Artifact.created_at).desc())
    ).all()
    kits: dict[str, TicketReviewKit] = {}
    replaced: set[str] = set()
    for artifact in rows:
        if artifact.ticket_id in replaced:
            continue
        if f'"{REVIEW_KEY}"' not in artifact.content_json:
            continue
        merged = kits.setdefault(artifact.ticket_id, TicketReviewKit())
        try:
            kit = _ArtifactContent.model_validate_json(artifact.content_json).review
        except ValidationError:
            logger.warning("review kit on artifact %s does not parse", artifact.id)
            merged.unreadable.append(artifact.id)
            continue
        if kit is None:
            continue
        merged.scene = merged.scene or kit.scene
        if not merged.steps and not merged.nothing_to_judge:
            merged.steps = kit.steps
            merged.nothing_to_judge = kit.nothing_to_judge
        merged.screenshots.extend(kit.screenshots)
        merged.links.extend(kit.links)
        merged.requests.extend(kit.requests)
        if kit.replaces_earlier:
            replaced.add(artifact.ticket_id)
    return kits


class _ArtifactContent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    review: ReviewKit | None = None


def has_video(artifact: Artifact) -> bool:
    """Whether this evidence's kit carries a video whose file is stored."""
    try:
        kit = _ArtifactContent.model_validate_json(artifact.content_json).review
    except ValidationError:
        logger.warning("review kit on artifact %s does not parse", artifact.id)
        return False
    return kit is not None and any(
        _VIDEO_ID.match(shot.capture_id) and capture_exists(artifact.ticket_id, shot.capture_id)
        for shot in kit.screenshots
    )


class EvidenceShots(BaseModel):
    """One evidence artifact's screenshots, as its agent attached them."""

    artifact_id: str
    title: str
    #: Naive UTC, as every artifact row stores it.
    created_at: datetime
    screenshots: list[ReviewScreenshot]


class TicketVisuals(BaseModel):
    """Every picture agents attached to one ticket, newest artifact first.

    Unlike `review_kits_for`, nothing is merged or hidden by ``replaces_earlier``:
    this is the record of what was shown, and an old build's pictures are still
    the ones a person may be looking for.
    """

    #: The ticket's UUID, which its captures are filed under; the request may
    #: have named it by external id.
    ticket_id: str
    items: list[EvidenceShots] = Field(default_factory=list)
    #: Kits that no longer parse, by artifact id — shown, never dropped quietly.
    unreadable: list[str] = Field(default_factory=list)


def ticket_visuals(session: Session, ticket_id: str) -> TicketVisuals:
    rows = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket_id, Artifact.kind == ArtifactKind.EVIDENCE)
        .order_by(col(Artifact.created_at).desc())
    ).all()
    visuals = TicketVisuals(ticket_id=ticket_id)
    for artifact in rows:
        if f'"{REVIEW_KEY}"' not in artifact.content_json:
            continue
        try:
            kit = _ArtifactContent.model_validate_json(artifact.content_json).review
        except ValidationError:
            logger.warning("review kit on artifact %s does not parse", artifact.id)
            visuals.unreadable.append(artifact.id)
            continue
        if kit is None or not kit.screenshots:
            continue
        visuals.items.append(
            EvidenceShots(
                artifact_id=artifact.id,
                title=artifact.title,
                created_at=artifact.created_at,
                screenshots=kit.screenshots,
            )
        )
    return visuals
