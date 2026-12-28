import fcntl
import os
import subprocess
import threading
import time
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from loregarden.services import reference_repo_service
from loregarden.services.reference_repo_service import (
    ParsedRepoUrl,
    ReferenceRepoError,
    clone_or_refresh,
    clone_path_for,
    is_cloned,
    parse_repo_url,
)


def _make_origin(tmp_path):
    """A real local repo to clone from, so the git plumbing is actually exercised."""
    origin = tmp_path / "origin"
    origin.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=origin, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "Test")
    (origin / "README.md").write_text("# reference\n", encoding="utf-8")
    (origin / "skills").mkdir()
    (origin / "skills" / "loop.py").write_text("# skill loop\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "init")
    return origin


@pytest.fixture(name="cache_dir")
def cache_dir_fixture(tmp_path, monkeypatch):
    root = tmp_path / "reference-cache"
    monkeypatch.setattr(
        reference_repo_service.settings, "reference_repo_cache_dir", str(root), raising=False
    )
    return root


def test_parse_repo_url_accepts_https_and_ssh():
    https = parse_repo_url("https://github.com/nousresearch/hermes-agent")
    assert (https.host, https.owner, https.name) == ("github.com", "nousresearch", "hermes-agent")
    assert https.slug == "github.com/nousresearch/hermes-agent"

    suffixed = parse_repo_url("https://github.com/nousresearch/hermes-agent.git/")
    assert suffixed.name == "hermes-agent"

    ssh = parse_repo_url("git@github.com:nousresearch/hermes-agent.git")
    assert ssh.slug == "github.com/nousresearch/hermes-agent"


def test_parse_repo_url_collapses_subgroups():
    parsed = parse_repo_url("https://gitlab.com/group/subgroup/project")
    assert parsed.owner == "group-subgroup"
    assert parsed.name == "project"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "not-a-url",
        "file:///etc/passwd",
        "ftp://github.com/owner/repo",
        "https:///owner/repo",
        "https://github.com/onlyowner",
        "https://user:token@github.com/owner/repo",
        "https://github.com/owner/../../etc",
        "--upload-pack=touch /tmp/pwned",
    ],
)
def test_parse_repo_url_rejects_unsafe_input(url):
    with pytest.raises(ReferenceRepoError):
        parse_repo_url(url)


def test_clone_path_stays_inside_the_cache(cache_dir):
    path = clone_path_for(parse_repo_url("https://github.com/owner/repo"))
    assert str(path).startswith(str(cache_dir.resolve()))


def test_clone_then_refresh_tracks_the_origin(tmp_path, cache_dir):
    origin = _make_origin(tmp_path)
    parsed = ParsedRepoUrl(url=f"file://{origin}", host="local", owner="o", name="reference")

    path, branch, head = clone_or_refresh(parsed)
    assert is_cloned(path)
    assert (path / "skills" / "loop.py").exists()
    assert branch == "main"

    (origin / "skills" / "new.py").write_text("# new\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=origin, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "second"], cwd=origin, check=True, capture_output=True)

    path, _, head_after = clone_or_refresh(parsed)
    assert head_after != head
    assert (path / "skills" / "new.py").exists()


def _local_clone(tmp_path):
    origin = _make_origin(tmp_path)
    parsed = ParsedRepoUrl(url=f"file://{origin}", host="local", owner="o", name="reference")
    path, _, _ = clone_or_refresh(parsed)
    return parsed, path


def test_refresh_clears_a_stale_lock_an_interrupted_git_left(tmp_path, cache_dir):
    parsed, path = _local_clone(tmp_path)
    old = time.time() - 3600
    stale = [path / ".git" / "index.lock", path / ".git" / "shallow.lock"]
    for lock in stale:
        lock.write_text("", encoding="utf-8")
        os.utime(lock, (old, old))

    clone_or_refresh(parsed)

    assert [lock for lock in stale if lock.exists()] == []


def test_refresh_leaves_a_fresh_lock_and_the_error_names_it(tmp_path, cache_dir):
    parsed, path = _local_clone(tmp_path)
    lock = path / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")

    with pytest.raises(ReferenceRepoError) as raised:
        clone_or_refresh(parsed)

    assert lock.exists()
    assert str(lock) in str(raised.value)


def test_refreshes_of_one_clone_run_one_at_a_time(tmp_path, cache_dir):
    parsed, path = _local_clone(tmp_path)
    git_started = threading.Event()
    failures: list[BaseException] = []
    real_run = reference_repo_service._run

    def run(*args, **kwargs):
        git_started.set()
        return real_run(*args, **kwargs)

    def refresh():
        try:
            clone_or_refresh(parsed)
        except BaseException as exc:  # noqa: BLE001 - re-asserted on the main thread below
            failures.append(exc)

    with mock.patch.object(reference_repo_service, "_run", side_effect=run):
        with (path.parent / f"{path.name}.refresh-lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            worker = threading.Thread(target=refresh)
            worker.start()
            assert not git_started.wait(0.5)
            fcntl.flock(held, fcntl.LOCK_UN)
        worker.join(30)
    assert git_started.is_set()
    assert not worker.is_alive()
    assert failures == []


def _add_repo(client: TestClient, tmp_path, cache_dir) -> dict:
    """Register a reference repo, cloning from a local origin instead of the network."""
    origin = _make_origin(tmp_path)
    real_parse = parse_repo_url

    def fake_parse(url: str):
        parsed = real_parse(url)
        return ParsedRepoUrl(
            url=f"file://{origin}", host=parsed.host, owner=parsed.owner, name=parsed.name
        )

    with mock.patch.object(reference_repo_service, "parse_repo_url", side_effect=fake_parse):
        response = client.post(
            "/api/reference-repos",
            json={
                "workspace_slug": "loregarden",
                "url": "https://github.com/nousresearch/hermes-agent",
                "notes": "self-improving agent platform",
            },
        )
    assert response.status_code == 200, response.text
    return response.json()


def test_reference_repo_crud(client: TestClient, tmp_path, cache_dir):
    repo = _add_repo(client, tmp_path, cache_dir)
    assert repo["slug"] == "github.com/nousresearch/hermes-agent"
    assert repo["cloned"] is True
    assert repo["head_sha"]

    listed = client.get("/api/reference-repos?workspace=loregarden").json()
    assert [item["id"] for item in listed] == [repo["id"]]

    deleted = client.delete(f"/api/reference-repos/{repo['id']}?remove_clone=true")
    assert deleted.status_code == 200
    assert client.get("/api/reference-repos?workspace=loregarden").json() == []
    assert not is_cloned(repo["local_path"])


def test_reference_repo_rejects_a_bad_url(client: TestClient):
    response = client.post(
        "/api/reference-repos",
        json={"workspace_slug": "loregarden", "url": "file:///etc"},
    )
    assert response.status_code == 400
