"""A ticket on a real checkout, and transition-gate evaluations recorded against it."""

from __future__ import annotations

import subprocess
from pathlib import Path

from loregarden.models.domain import GateOutcome, Ticket, WorkItemType, Workspace
from loregarden.services.gates.gate_evidence import gate_config_digest
from loregarden.services.gates.gate_observability import record_gate_evaluation
from loregarden.services.gates.gate_runner import GateRunResult
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_profile import GatesConfig
from sqlmodel import Session, SQLModel, create_engine

COMMANDS = ["ruff check {repo_root}/server", "mypy-changed.sh --repo {repo_root}"]


def ticket_on_checkout(tmp_path: Path, repo: Path) -> tuple[Session, Ticket]:
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    # Committed before the ticket that names it: one flush can emit the ticket
    # first, since the two are joined by a bare foreign key column.
    session.add(Workspace(id="ws", slug="ws", name="WS", repo_path=str(repo)))
    session.commit()
    ticket = Ticket(
        id="t1",
        external_id="42-gate-evidence",
        workspace_id="ws",
        title="Gate evidence",
        work_item_type=WorkItemType.TASK,
    )
    session.add(ticket)
    session.commit()
    return session, ticket


def gates(commands: list[str] | None = None) -> GatesConfig:
    return GatesConfig(enabled=True, commands=list(COMMANDS if commands is None else commands))


def record_gate(
    session: Session,
    ticket: Ticket,
    outcome: GateOutcome,
    *,
    commands: list[str] | None = None,
    message: str = "",
    command: str = "",
) -> None:
    """What `record_gate_evaluation` writes for an evaluation that returned `outcome`."""
    config = gates(commands)
    record_gate_evaluation(
        session,
        OrchestrationCallbackService(session),
        ticket,
        None,
        GateRunResult(
            ok=outcome is GateOutcome.PASSED,
            outcome=outcome,
            message=message,
            command=command,
            commands=tuple(config.commands),
            config_digest=gate_config_digest(config),
        ),
        from_stage="implement",
        to_stage="review",
    )


def commit(repo: Path, name: str = "next.txt") -> None:
    """Move HEAD: a new commit on a clean tree."""
    (repo / name).write_text(name, encoding="utf-8")
    for args in (["add", "-A"], ["commit", "-q", "-m", name]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
