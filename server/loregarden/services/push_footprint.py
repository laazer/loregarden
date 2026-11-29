"""What another workspace's pre-push commands reserve on the host ledger.

Every repo on this machine pushes through the same CPU and memory. loregarden's
own pre-push queues through `capacity-run.sh`; the other workspaces' pre-push
commands are wrapped the same way by `scripts/install-workspace-hooks.sh`, and
each wrapped command asks for its size here, by workspace and command name, at
push time. Changing a size is a row update, never a reinstall.

**Per command.** blobert's Python pass runs the whole suite under coverage
across every core; its Godot pass is one process. One number for the repo is
wrong for one of them, so a row is keyed by the lefthook command name, and the
row under `DEFAULT_PUSH_COMMAND` covers commands with no row of their own.

**With nothing recorded** the command reserves `FALLBACK_FOOTPRINT`, and the
wrapper says so and names the tool that sets one. Heavy, because an unsized
suite that queues longer than it needed costs minutes, and one that runs beside
two others on a machine already in swap costs the run.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import (
    DEFAULT_PUSH_COMMAND,
    DockerFootprint,
    Workspace,
    WorkspacePushFootprint,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.docker_capacity import CLASS_WEIGHTS
from sqlmodel import Session, col, select

#: What a pre-push command with no recorded footprint, and no workspace default,
#: reserves. See the module docstring for why it is the large one.
FALLBACK_FOOTPRINT = DockerFootprint.HEAVY


class PushFootprintError(ValueError):
    """A footprint that cannot be recorded or resolved, with the reason."""


@dataclass(frozen=True)
class ResolvedFootprint:
    footprint: DockerFootprint
    cpus: float
    memory_mb: int
    #: Where it came from, as the wrapper prints it: the command's own row, the
    #: workspace default, or the fallback.
    source: str
    instrument: str = ""
    instrument_for: str = ""


@dataclass(frozen=True)
class FootprintSpec:
    """One row to record. `cpus`/`memory_mb` only for `DockerFootprint.CUSTOM`."""

    command: str
    footprint: DockerFootprint
    cpus: float = 0.0
    memory_mb: int = 0
    instrument: str = ""
    instrument_for: str = ""

    def validate(self) -> None:
        if not self.command.strip():
            raise PushFootprintError(
                f"name the lefthook command, or {DEFAULT_PUSH_COMMAND!r} for the workspace default"
            )
        if self.footprint is DockerFootprint.CUSTOM:
            if self.cpus <= 0 or self.memory_mb <= 0:
                raise PushFootprintError("a custom footprint needs both cpus and memory_mb above 0")
        elif self.footprint not in CLASS_WEIGHTS:
            sizes = ", ".join(size.value for size in CLASS_WEIGHTS)
            raise PushFootprintError(
                f"{self.footprint.value!r} is not a size a push can hold; use one of {sizes} or custom"
            )
        elif self.cpus or self.memory_mb:
            raise PushFootprintError(
                f"cpus and memory_mb are for a custom footprint; {self.footprint.value} has its own"
            )
        if bool(self.instrument.strip()) != bool(self.instrument_for.strip()):
            raise PushFootprintError(
                "an instrument needs instrument_for (the tests it is applied to and what it "
                "catches there), and instrument_for needs the instrument it describes"
            )


def _workspace(session: Session, slug: str) -> Workspace:
    workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if workspace is None:
        raise PushFootprintError(f"no workspace with slug {slug!r}")
    return workspace


def _row(session: Session, workspace_id: str, command: str) -> WorkspacePushFootprint | None:
    return session.exec(
        select(WorkspacePushFootprint).where(
            WorkspacePushFootprint.workspace_id == workspace_id,
            WorkspacePushFootprint.command == command,
        )
    ).first()


def resolve_push_footprint(session: Session, slug: str, command: str) -> ResolvedFootprint:
    """The size `command` of workspace `slug` reserves: its row, the default, or the fallback."""
    workspace = _workspace(session, slug)
    for key, source in ((command, f"{slug}/{command}"), (DEFAULT_PUSH_COMMAND, f"{slug} default")):
        row = _row(session, workspace.id, key)
        if row is not None:
            return ResolvedFootprint(
                footprint=row.footprint,
                cpus=row.cpus,
                memory_mb=row.memory_mb,
                source=source,
                instrument=row.instrument,
                instrument_for=row.instrument_for,
            )
    return ResolvedFootprint(
        footprint=FALLBACK_FOOTPRINT,
        cpus=0.0,
        memory_mb=0,
        source=(
            f"nothing recorded for {slug}/{command}; the fallback "
            f"(set one with loregarden_set_push_footprint)"
        ),
    )


def set_push_footprint(session: Session, slug: str, spec: FootprintSpec) -> WorkspacePushFootprint:
    """Record or replace one command's footprint. Takes effect on the next push."""
    spec.validate()
    workspace = _workspace(session, slug)
    row = _row(session, workspace.id, spec.command) or WorkspacePushFootprint(
        workspace_id=workspace.id, command=spec.command
    )
    row.footprint = spec.footprint
    row.cpus = spec.cpus
    row.memory_mb = spec.memory_mb
    row.instrument = spec.instrument.strip()
    row.instrument_for = spec.instrument_for.strip()
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def clear_push_footprint(session: Session, slug: str, command: str) -> bool:
    """Remove one command's row; it then reserves the workspace default. Whether one existed."""
    workspace = _workspace(session, slug)
    row = _row(session, workspace.id, command)
    if row is None:
        return False
    session.delete(row)
    session.commit()
    return True


def list_push_footprints(session: Session, slug: str) -> list[WorkspacePushFootprint]:
    workspace = _workspace(session, slug)
    return list(
        session.exec(
            select(WorkspacePushFootprint)
            .where(WorkspacePushFootprint.workspace_id == workspace.id)
            .order_by(col(WorkspacePushFootprint.command))
        )
    )
