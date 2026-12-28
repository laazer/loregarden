"""Behavioral tests for dev preview config, reachability probe, REST endpoint, and repo config.

Covers spec R3, R7 (REST surface), R8, R9, and R10 for lg-design-mode-344, plus
break-pass mutation-killing edge cases.
"""

from __future__ import annotations

import logging
import socket
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from loregarden.config import settings
from loregarden.models.domain import Workspace
from loregarden.services import dev_preview
from loregarden.services.dev_preview import (
    CONFIG_FILE,
    PreviewConfig,
    PreviewState,
    PreviewStatus,
    preview_status,
)
from sqlmodel import Session
from tests.repo_paths import REPO_ROOT


def _make_workspace(root: Path, slug: str = "demo") -> Workspace:
    return Workspace(slug=slug, name="Demo", repo_path=str(root))


def _write_config(root: Path, content: str) -> Path:
    path = root / CONFIG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


class TestPreviewStatusService:
    """R3: preview_status reads .loregarden/preview.yaml and probes loopback TCP."""

    def test_missing_file_returns_unconfigured(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        status = preview_status(ws)

        assert isinstance(status, PreviewStatus)
        assert status.state == PreviewState.UNCONFIGURED
        assert status.url is None
        assert status.error is None
        assert status.config_path.endswith(".loregarden/preview.yaml")

    @pytest.mark.parametrize(
        "raw_yaml",
        [
            pytest.param("url: [", id="malformed-yaml"),
            pytest.param("- http://localhost:5173\n", id="non-mapping-list"),
            pytest.param("http://localhost:5173\n", id="non-mapping-scalar"),
            pytest.param("", id="empty-file"),
            pytest.param("other: 123\n", id="missing-url-and-unknown-key"),
            pytest.param("url: http://localhost:5173\nextra: true\n", id="extra-key-forbidden"),
            pytest.param("url: ftp://localhost:1\n", id="non-http-scheme-ftp"),
            pytest.param("url: javascript:alert(1)\n", id="non-http-scheme-javascript"),
            pytest.param("url: file:///etc/hosts\n", id="non-http-scheme-file"),
            pytest.param("url: http://example.com:80\n", id="non-loopback-host"),
            pytest.param("url: http://0.0.0.0:5173\n", id="wildcard-bind-not-loopback"),
            pytest.param(
                "url: http://localhost.evil.com:5173\n", id="subdomain-spoof-not-loopback"
            ),
            pytest.param("url: http://u:p@localhost:1\n", id="userinfo-user-and-pass"),
            pytest.param("url: http://user@localhost:1\n", id="userinfo-user-only"),
            pytest.param("url: http://localhost:notaport\n", id="invalid-port-string"),
            pytest.param("url: http://localhost:99999\n", id="invalid-port-out-of-range"),
        ],
    )
    def test_invalid_configs_return_invalid_and_log_warning(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        raw_yaml: str,
    ) -> None:
        _write_config(tmp_path, raw_yaml)
        ws = _make_workspace(tmp_path)

        with caplog.at_level(logging.WARNING):
            status = preview_status(ws)

        assert status.state == PreviewState.INVALID
        assert status.error
        assert any(record.levelno >= logging.WARNING for record in caplog.records)

    def test_real_listening_socket_is_reachable(self, tmp_path: Path) -> None:
        """R3: real ephemeral socket bound on 127.0.0.1:0 probes as reachable."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]

            _write_config(tmp_path, f"url: http://127.0.0.1:{port}\n")
            status = preview_status(_make_workspace(tmp_path))

        assert status.state == PreviewState.REACHABLE
        assert status.url == f"http://127.0.0.1:{port}"
        assert status.error is None

    def test_bound_then_closed_port_is_unreachable(self, tmp_path: Path) -> None:
        """R3: a port that was bound and then closed probes as unreachable (not error)."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            port = srv.getsockname()[1]

        _write_config(tmp_path, f"url: http://127.0.0.1:{port}\n")
        status = preview_status(_make_workspace(tmp_path))

        assert status.state == PreviewState.UNREACHABLE
        assert status.url == f"http://127.0.0.1:{port}"
        assert status.error is None

    @pytest.mark.parametrize(
        ("url", "expected_host", "expected_port"),
        [
            pytest.param("http://localhost", "localhost", 80, id="http-default-port-80"),
            pytest.param("https://localhost", "localhost", 443, id="https-default-port-443"),
            pytest.param(
                "HTTP://LOCALHOST:5174", "localhost", 5174, id="uppercase-scheme-and-host"
            ),
            pytest.param("http://[::1]:5175", "::1", 5175, id="ipv6-loopback"),
        ],
    )
    def test_break_default_ports_case_and_ipv6_pass_exact_connect_args(
        self,
        tmp_path: Path,
        url: str,
        expected_host: str,
        expected_port: int,
    ) -> None:
        """Break pass: kills mutations that drop default ports, fail on uppercase/IPv6, or skip 0.5s timeout."""
        _write_config(tmp_path, f"url: {url}\n")
        calls: list[tuple[tuple[str, int], float]] = []
        closed = False

        class _FakeSock:
            def close(self) -> None:
                nonlocal closed
                closed = True

            def __enter__(self) -> _FakeSock:
                return self

            def __exit__(self, *args: object) -> None:
                self.close()

        def fake_connect(addr: tuple[str, int], timeout: float = 0.0) -> _FakeSock:
            calls.append((addr, timeout))
            return _FakeSock()

        status = preview_status(_make_workspace(tmp_path), connect=fake_connect)

        assert status.state == PreviewState.REACHABLE
        assert calls == [((expected_host, expected_port), 0.5)]
        assert closed is True

    def test_break_connect_timeout_returns_unreachable(self, tmp_path: Path) -> None:
        """Break pass: kills a mutation that lets TimeoutError escape instead of returning unreachable."""
        _write_config(tmp_path, "url: http://localhost:5174\n")

        def timed_out(addr: tuple[str, int], timeout: float = 0.0) -> object:
            raise TimeoutError("timed out")

        status = preview_status(_make_workspace(tmp_path), connect=timed_out)
        assert status.state == PreviewState.UNREACHABLE
        assert status.url == "http://localhost:5174"
        assert status.error is None

    def test_preview_config_model_forbids_extra_fields(self) -> None:
        """Break pass: pins PreviewConfig extra='forbid' directly."""
        with pytest.raises(ValueError):
            PreviewConfig(url="http://localhost:5173", unexpected="nope")  # type: ignore[call-arg]


class TestPreviewStatusEndpoint:
    """R3 & R7: GET /api/workspaces/{slug}/preview returns PreviewStatus or 404."""

    def test_unknown_slug_returns_404(self, client: TestClient) -> None:
        response = client.get("/api/workspaces/no-such-workspace-slug/preview")
        assert response.status_code == 404

    def test_endpoint_returns_each_state(
        self, client: TestClient, db_session: Session, tmp_path: Path
    ) -> None:
        ws = Workspace(slug="preview-ws", name="Preview WS", repo_path=str(tmp_path))
        db_session.add(ws)
        db_session.commit()

        # 1. unconfigured
        res = client.get("/api/workspaces/preview-ws/preview")
        assert res.status_code == 200
        assert res.json()["state"] == "unconfigured"
        assert res.json()["url"] is None

        # 2. invalid
        _write_config(tmp_path, "url: ftp://localhost:1\n")
        res = client.get("/api/workspaces/preview-ws/preview")
        assert res.status_code == 200
        assert res.json()["state"] == "invalid"
        assert res.json()["error"]

        # 3. reachable (real ephemeral socket)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            _write_config(tmp_path, f"url: http://127.0.0.1:{port}\n")
            res = client.get("/api/workspaces/preview-ws/preview")
            assert res.status_code == 200
            assert res.json()["state"] == "reachable"
            assert res.json()["url"] == f"http://127.0.0.1:{port}"

        # 4. unreachable (socket now closed)
        res = client.get("/api/workspaces/preview-ws/preview")
        assert res.status_code == 200
        assert res.json()["state"] == "unreachable"
        assert res.json()["url"] == f"http://127.0.0.1:{port}"


class TestLoregardenCommittedPreviewConfig:
    """R8: loregarden's own .loregarden/preview.yaml is committed, not ignored, and valid."""

    def test_preview_yaml_is_not_gitignored(self) -> None:
        result = subprocess.run(
            ["git", "check-ignore", ".loregarden/preview.yaml"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1, f".loregarden/preview.yaml is ignored: {result.stdout}"

    def test_preview_yaml_exists_and_is_not_invalid(self) -> None:
        config_path = REPO_ROOT / ".loregarden" / "preview.yaml"
        assert config_path.is_file(), "Expected .loregarden/preview.yaml to exist at repo root"

        ws = Workspace(slug="loregarden", name="Loregarden", repo_path=str(REPO_ROOT))
        status = preview_status(
            ws, connect=lambda _addr, timeout=0.5: (_ for _ in ()).throw(OSError("closed"))
        )

        assert status.state != PreviewState.INVALID, f"Repo preview.yaml is invalid: {status.error}"
        assert status.url == "http://localhost:5173"


class TestEmptyRepoPathPreview:
    """R9: empty or whitespace repo_path reads no file and never borrows loregarden's config."""

    @pytest.mark.parametrize("repo_path", ["", "   ", "\t\n "])
    def test_empty_repo_path_returns_unconfigured_without_reading_or_connecting(
        self, tmp_path: Path, repo_path: str
    ) -> None:
        """R9: even when settings.repo_root has a reachable preview.yaml, empty repo_path reads nothing."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            _write_config(tmp_path, f"url: http://127.0.0.1:{port}\n")

            ws = Workspace(slug="empty-ws", name="Empty WS", repo_path=repo_path)
            connect_calls: list[object] = []

            def fail_if_read(*_args: object, **_kwargs: object) -> object:
                raise AssertionError(
                    "preview_status must not touch the filesystem for empty repo_path"
                )

            def record_connect(addr: tuple[str, int], timeout: float = 0.0) -> object:
                connect_calls.append((addr, timeout))
                raise AssertionError("preview_status must not connect for empty repo_path")

            with (
                patch.object(settings, "repo_root", tmp_path),
                patch.object(dev_preview, "_load", side_effect=fail_if_read),
                patch.object(Path, "is_file", side_effect=fail_if_read),
                patch.object(Path, "read_text", side_effect=fail_if_read),
            ):
                status = preview_status(ws, connect=record_connect)

        assert status.state == PreviewState.UNCONFIGURED
        assert status.url is None
        assert status.error is not None
        assert "repo_path" in status.error
        assert status.config_path == CONFIG_FILE.as_posix()
        assert not status.config_path.startswith(str(tmp_path))
        assert connect_calls == []

    def test_nonexistent_repo_path_still_returns_unconfigured_with_no_error(
        self, tmp_path: Path
    ) -> None:
        """R9 regression: ROOT_NOT_A_DIRECTORY keeps v1 behaviour (unconfigured, error None)."""
        missing_root = tmp_path / "does-not-exist"
        ws = _make_workspace(missing_root)
        status = preview_status(ws)

        assert status.state == PreviewState.UNCONFIGURED
        assert status.url is None
        assert status.error is None

    def test_endpoint_empty_repo_path_returns_unconfigured_without_loregarden_url(
        self, client: TestClient, db_session: Session
    ) -> None:
        """R9 break pass: REST endpoint for empty repo_path never returns loregarden's preview URL."""
        ws = Workspace(slug="empty-repo-ws", name="Empty Repo WS", repo_path="")
        db_session.add(ws)
        db_session.commit()

        res = client.get("/api/workspaces/empty-repo-ws/preview")
        assert res.status_code == 200
        body = res.json()
        assert body["state"] == "unconfigured"
        assert body["url"] is None
        assert body["error"] and "repo_path" in body["error"]
        assert body["config_path"] == ".loregarden/preview.yaml"


_FORBIDDEN_ERROR_FRAGMENTS = (
    "validation error for",
    "[type=",
    "errors.pydantic.dev",
    "Value error,",
    "\n",
)


class TestInvalidConfigPlainSentence:
    """R10: invalid preview.yaml produces one plain sentence without pydantic framing or config_path."""

    @pytest.mark.parametrize(
        ("raw_yaml", "expected_exact", "expected_prefix"),
        [
            pytest.param(
                "url: [",
                None,
                "the file is not valid YAML (line 1, column",
                id="malformed-yaml",
            ),
            pytest.param(
                "- a\n",
                "the file must be a mapping with a url key.",
                None,
                id="non-mapping-list",
            ),
            pytest.param(
                "",
                "the file must be a mapping with a url key.",
                None,
                id="empty-file",
            ),
            pytest.param(
                "other: 1\n",
                "url is required; unknown key 'other' (only url is allowed).",
                None,
                id="missing-url-and-unknown-key",
            ),
            pytest.param(
                "url: http://localhost:5173\nx: 1\n",
                "unknown key 'x' (only url is allowed).",
                None,
                id="extra-key",
            ),
            pytest.param(
                "url: ftp://localhost:1\n",
                "url must be http or https, not 'ftp'.",
                None,
                id="non-http-scheme-ftp",
            ),
            pytest.param(
                "url: http://example.com:80\n",
                "url host must be one of 127.0.0.1, ::1, localhost.",
                None,
                id="non-loopback-host",
            ),
            pytest.param(
                "url: http://u:p@localhost:1\n",
                "url must not carry a user or password.",
                None,
                id="userinfo",
            ),
            pytest.param(
                "url: http://localhost:99999\n",
                "Port out of range 0-65535.",
                None,
                id="port-out-of-range",
            ),
            pytest.param(
                "url: 5\n",
                "url must be a string.",
                None,
                id="url-not-string",
            ),
        ],
    )
    def test_invalid_error_is_one_plain_sentence(
        self,
        tmp_path: Path,
        raw_yaml: str,
        expected_exact: str | None,
        expected_prefix: str | None,
    ) -> None:
        _write_config(tmp_path, raw_yaml)
        status = preview_status(_make_workspace(tmp_path))

        assert status.state == PreviewState.INVALID
        assert status.error is not None
        for forbidden in (*_FORBIDDEN_ERROR_FRAGMENTS, status.config_path):
            assert forbidden not in status.error, (
                f"Forbidden fragment {forbidden!r} found in {status.error!r}"
            )
        assert status.error.endswith(".")
        assert not status.error.endswith("..")
        if expected_exact is not None:
            assert status.error == expected_exact
        if expected_prefix is not None:
            assert status.error.startswith(expected_prefix)

    def test_non_utf8_file_reports_plain_sentence(self, tmp_path: Path) -> None:
        """R10 break pass: UnicodeDecodeError maps to plain sentence without config_path."""
        path = tmp_path / CONFIG_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xfe\x00\x01")

        status = preview_status(_make_workspace(tmp_path))

        assert status.state == PreviewState.INVALID
        assert status.error == "the file is not UTF-8 text."
        assert status.config_path not in status.error

    def test_unreadable_file_reports_plain_oserror_sentence(self, tmp_path: Path) -> None:
        """R10 break pass: OSError maps to plain sentence using strerror without config_path."""
        _write_config(tmp_path, "url: http://localhost:5173\n")
        err = PermissionError(13, "Permission denied")

        with patch.object(Path, "read_text", side_effect=err):
            status = preview_status(_make_workspace(tmp_path))

        assert status.state == PreviewState.INVALID
        assert status.error == "the file could not be read (Permission denied)."
        assert status.config_path not in status.error
