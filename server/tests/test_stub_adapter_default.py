"""The local stub is never what a workspace gets by default (lg-protocol-executors-2843)."""

import os
from unittest import mock

from loregarden.config import Settings
from loregarden.models.domain import Workspace
from loregarden.models.domain.enums import CliAdapter, utcnow
from loregarden.services import cli_settings
from loregarden.services.stub_adapter_invariant import (
    NO_WORKSPACE_RUNS_ON_AN_UNPINNED_STUB,
    workspaces_on_an_unpinned_stub,
)
from sqlmodel import Session

_ENV_PIN = "LOREGARDEN_CLI_ADAPTER"


def _without_env_pin() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key != _ENV_PIN}


def _workspace(session: Session, slug: str, *, cli_adapter: str = "", archived: bool = False):
    workspace = Workspace(
        slug=slug,
        name=slug,
        repo_path=f"/tmp/{slug}",
        cli_adapter=cli_adapter,
        archived_at=utcnow() if archived else None,
    )
    session.add(workspace)
    session.commit()
    return workspace


def test_a_workspace_with_no_provider_resolves_to_a_real_harness():
    """The shipped default, read with no env pin, is a harness that runs a model."""
    with mock.patch.dict(os.environ, _without_env_pin(), clear=True):
        shipped = Settings()
        with mock.patch.object(cli_settings, "settings", shipped):
            resolved = cli_settings.resolve_effective_adapter(workspace=Workspace(slug="bare"))

    assert shipped.cli_adapter != CliAdapter.LOCAL
    assert resolved != CliAdapter.LOCAL


def test_the_stub_still_runs_where_it_is_pinned():
    with mock.patch.dict(os.environ, _without_env_pin(), clear=True):
        pinned = Workspace(slug="dev", cli_adapter=CliAdapter.LOCAL)
        assert cli_settings.resolve_effective_adapter(workspace=pinned) == CliAdapter.LOCAL
        assert cli_settings.adapter_pin_source(workspace=pinned) == "workspace"


def test_the_invariant_reports_a_workspace_on_an_unpinned_stub(db_session):
    bare = _workspace(db_session, "bare")
    mine = {
        bare.id,
        _workspace(db_session, "pinned", cli_adapter=CliAdapter.CURSOR).id,
        _workspace(db_session, "pinned-stub", cli_adapter=CliAdapter.LOCAL).id,
        _workspace(db_session, "gone", archived=True).id,
    }
    stub_default = Settings(cli_adapter=CliAdapter.LOCAL)

    with (
        mock.patch.dict(os.environ, _without_env_pin(), clear=True),
        mock.patch.object(cli_settings, "settings", stub_default),
    ):
        found = workspaces_on_an_unpinned_stub(db_session)
        violations = NO_WORKSPACE_RUNS_ON_AN_UNPINNED_STUB.detect(db_session)

    assert {workspace.id for workspace in found} & mine == {bare.id}
    assert {violation.subject_id for violation in violations} & mine == {bare.id}


def test_the_invariant_is_quiet_on_a_real_default(db_session):
    _workspace(db_session, "bare")

    with mock.patch.dict(os.environ, _without_env_pin(), clear=True):
        with mock.patch.object(cli_settings, "settings", Settings()):
            assert workspaces_on_an_unpinned_stub(db_session) == []
