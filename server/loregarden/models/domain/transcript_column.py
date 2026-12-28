"""The column type that keeps `agent_runs.stdout` compact on every write.

A guard at the column rather than at each writer: `complete_run`, `stage_ask`,
the integration merge agent and the external harness all assign `run.stdout`,
and the next writer would be one more place to forget. Binding through this
type means no ORM write can store an uncompacted transcript
(`core.transcript_compaction` says what is kept).
"""

from __future__ import annotations

from typing import Any

from loregarden.core.transcript_compaction import compact_transcript
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator
from sqlmodel import AutoString


class CompactTranscript(TypeDecorator[str]):
    """A string column whose value is compacted as it is bound."""

    impl = AutoString
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        if value is None:
            return value
        return compact_transcript(value)
