"""A Rules read holds one transcript at a time, and none once it has answered.

The first version loaded every ended run's stdout into a list and kept the parsed
copies in a module-level cache until the next read. On live data that is 8.6 GB a
request, and it is the likely cause of the 64 GB Mac running out of memory on
2026-12-30. Measured by allocation, so it holds however a transcript is kept: a
list of runs, a session, a cache.
"""

from __future__ import annotations

import gc
import json
import tracemalloc
from collections.abc import Callable

import pytest
from loregarden.models.domain import AgentRun
from loregarden.services.agent_rules import view
from sqlmodel import Session, func, select
from tests.agent_rules_support import (
    add_agent,
    bash_transcript,
    commands_rule,
    ended_run,
    workspace,
)

RUNS = 40
#: Under the size at which `CompactTranscript` starts cutting a whole run.
TRANSCRIPT_BYTES = 600_000
#: Assistant text, which `CompactTranscript` keeps whole when a run is stored; other
#: filler is cut on write. The dash makes it two bytes a character in memory, as most
#: stored transcripts are.
_SAID = json.dumps(
    {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": "\u2013" * 1000}]},
    },
    ensure_ascii=False,
)
_FILLER = "\n".join([_SAID] * (TRANSCRIPT_BYTES // (2 * len(_SAID)) + 1))


Read = Callable[[Session, str], int]


def _index(session: Session, _rule_id: str) -> int:
    return view.agent_rule_break_index(session).breaks["memory-agent"]


def _rules_tab(session: Session, rule_id: str) -> int:
    rows = view.agent_rules_view(session, "memory-agent").every_agent_rules
    return next(row.broken_count for row in rows if row.id == rule_id)


def _breaks(session: Session, rule_id: str) -> int:
    return len(view.agent_rule_breaks(session, "memory-agent", rule_id).runs)


@pytest.mark.parametrize("read", [_index, _rules_tab, _breaks])
def test_a_read_never_holds_the_transcripts_together(db_session: Session, read: Read) -> None:
    session = db_session
    ws = workspace(session)
    add_agent(session, "memory-agent")
    rule_id = commands_rule(session).id
    for number in range(RUNS):
        ended_run(
            session,
            ws.id,
            agent_id="memory-agent",
            run_code=f"MEM-{number}",
            stdout=f"{bash_transcript('git stash')}\n{_FILLER}",
        )
    stored = session.exec(select(func.min(func.length(AgentRun.stdout)))).one()
    assert stored * 2 >= TRANSCRIPT_BYTES, "compaction cut the filler; the test would prove nothing"
    read(session, rule_id)  # the first fill and the imports are not what is measured
    session.expunge_all()
    gc.collect()

    tracemalloc.start()
    try:
        broke = read(session, rule_id)
        _, peak = tracemalloc.get_traced_memory()
        gc.collect()
        kept, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert broke >= RUNS, "the runs were not judged, so the figures below mean nothing"
    # Reading one transcript costs a few copies of it: the driver's, the lines, the parse.
    assert peak < 8 * TRANSCRIPT_BYTES
    assert kept < TRANSCRIPT_BYTES
