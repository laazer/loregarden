"""Where a workspace's own dev server answers, and whether it is answering now.

``.loregarden/preview.yaml`` names the URL the dashboard's Preview section
frames:

    url: http://localhost:5173

The URL is a property of the repository's dev setup (the port its dev server
binds), so it is versioned with the repository like ``review.yaml``, not stored
on the workspace row.

The dev server is started outside loregarden (``task dev`` or the like), so
"not running" is the normal state, not a failure: ``unreachable`` carries no
error. Only a file that cannot be read as a preview config is ``invalid``.

The URL must be http(s) on a loopback host (``localhost``, ``127.0.0.1``,
``::1``) with no userinfo. The frame is loaded by the app on this machine, and
the probe below connects from the server; a config that pointed either at
another host would make the dashboard a way to reach it.
"""

from __future__ import annotations

import logging
import socket
from collections.abc import Callable
from contextlib import AbstractContextManager
from enum import StrEnum
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

import yaml
from loregarden.models.domain import Workspace, WorkspaceRootReason
from loregarden.services.workspace_paths import resolve_workspace_root_with_reason
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from pydantic_core import ErrorDetails

logger = logging.getLogger(__name__)

CONFIG_FILE = Path(".loregarden") / "preview.yaml"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
DEFAULT_PORTS = {"http": 80, "https": 443}
#: Long enough for a local server under load to accept, short enough that a
#: dashboard poll never waits on a port nothing listens on.
CONNECT_TIMEOUT_SECONDS = 0.5

Connect = Callable[..., AbstractContextManager[object]]


class PreviewState(StrEnum):
    UNCONFIGURED = "unconfigured"
    INVALID = "invalid"
    UNREACHABLE = "unreachable"
    REACHABLE = "reachable"


def _loopback_target(url: SplitResult) -> tuple[str, int]:
    """The host and port a validated URL names. Raises ValueError otherwise."""
    scheme = url.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise ValueError(f"url must be http or https, not {url.scheme or 'no scheme'!r}")
    if url.username is not None or url.password is not None:
        raise ValueError("url must not carry a user or password")
    host = (url.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError(f"url host must be one of {', '.join(sorted(LOOPBACK_HOSTS))}")
    port = url.port  # raises ValueError on a non-numeric or out-of-range port
    return host, port if port is not None else DEFAULT_PORTS[scheme]


class PreviewConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str

    @field_validator("url")
    @classmethod
    def _loopback_http(cls, value: str) -> str:
        _loopback_target(urlsplit(value.strip()))
        return value.strip()

    def target(self) -> tuple[str, int]:
        return _loopback_target(urlsplit(self.url))


class PreviewStatus(BaseModel):
    state: PreviewState
    url: str | None = None
    config_path: str
    error: str | None = None


#: Operator wording per pydantic error type; ``{loc}`` is the dotted field path.
#: ``value_error`` is absent: its sentence is the validator's own ValueError text.
_VALIDATION_SENTENCES = {
    "model_type": "the file must be a mapping with a url key",
    "missing": "{loc} is required",
    "extra_forbidden": "unknown key {loc!r} (only url is allowed)",
    "string_type": "{loc} must be a string",
}


class InvalidPreviewConfig(Exception):
    """A preview.yaml that cannot be used, carrying one sentence an operator can act on.

    The sentence never names the file's path: the client already renders
    ``<config_path> cannot be used: <sentence>``.
    """

    def __init__(self, text: str) -> None:
        super().__init__(" ".join(text.split()).rstrip(".") + ".")


def _validation_part(error: ErrorDetails) -> str:
    loc = ".".join(str(part) for part in error["loc"])
    template = _VALIDATION_SENTENCES.get(error["type"])
    if template is not None:
        return template.format(loc=loc)
    cause = error.get("ctx", {}).get("error")
    if cause is not None:
        return str(cause)
    return f"{loc or 'the file'}: {error['msg']}"


def _parse_yaml(text: str) -> object:
    try:
        return yaml.safe_load(text)
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark
        if mark is None:
            raise InvalidPreviewConfig("the file is not valid YAML") from exc
        raise InvalidPreviewConfig(
            f"the file is not valid YAML (line {mark.line + 1}, column {mark.column + 1})"
        ) from exc
    except yaml.YAMLError as exc:
        raise InvalidPreviewConfig("the file is not valid YAML") from exc


def _load(path: Path) -> PreviewConfig:
    """The config at ``path``. Raises InvalidPreviewConfig when it cannot be used."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidPreviewConfig("the file is not UTF-8 text") from exc
    except OSError as exc:
        raise InvalidPreviewConfig(f"the file could not be read ({exc.strerror or exc})") from exc
    raw = _parse_yaml(text)
    try:
        return PreviewConfig.model_validate(raw)
    except ValidationError as exc:
        raise InvalidPreviewConfig("; ".join(_validation_part(e) for e in exc.errors())) from exc


def preview_status(
    workspace: Workspace, *, connect: Connect = socket.create_connection
) -> PreviewStatus:
    root, reason = resolve_workspace_root_with_reason(workspace)
    if reason is WorkspaceRootReason.EMPTY_REPO_PATH:
        # An empty repo_path resolves onto loregarden's own checkout, whose
        # preview.yaml names loregarden's dev server, not this workspace's.
        return PreviewStatus(
            state=PreviewState.UNCONFIGURED,
            config_path=CONFIG_FILE.as_posix(),
            error=(
                "This workspace has no repo_path set, so there is no repository "
                f"to read {CONFIG_FILE.as_posix()} from."
            ),
        )
    path = root / CONFIG_FILE
    if not path.is_file():
        return PreviewStatus(state=PreviewState.UNCONFIGURED, config_path=str(path))
    try:
        config = _load(path)
    except InvalidPreviewConfig as exc:
        logger.warning(
            "preview config for %s is invalid: %s (%r)", workspace.slug, exc, exc.__cause__
        )
        return PreviewStatus(state=PreviewState.INVALID, config_path=str(path), error=str(exc))
    try:
        with connect(config.target(), timeout=CONNECT_TIMEOUT_SECONDS):
            pass
    except OSError:
        # silent-ok: nothing listening is the normal state of an external dev server
        return PreviewStatus(state=PreviewState.UNREACHABLE, url=config.url, config_path=str(path))
    return PreviewStatus(state=PreviewState.REACHABLE, url=config.url, config_path=str(path))
