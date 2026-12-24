"""What each source file of an import is now represented by (R9).

Split out of `ticket_import_service` because it answers a different question:
the service decides what gets created, this records what each *file* became so
the operator can tell which source files the workspace now holds the work of.

`complete` is deliberately not "no errors". A file whose ticket landed and
whose edge silently did not is exactly the failure the result step exists to
make visible, and "no errors" reads true for it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from loregarden.models.domain import TicketImportItem, TicketImportSourceFile


def display_path(item: TicketImportItem) -> str:
    """How a file is named in the report.

    `source_relative_path` where the item came from a browsed path. Content
    posted in a request body has no path on this machine at all, so the
    display name it arrived under is all there is to name it by — that is an
    absent path, not a basename standing in for one (R4/X6).
    """
    return item.source_relative_path or item.source_label


@dataclass
class _FileLedger:
    source_path: str
    source_relative_path: str
    expected_items: int = 0
    ticket_ids: list[str] = field(default_factory=list)
    external_ids: list[str] = field(default_factory=list)
    edges_created: int = 0
    edges_expected: int = 0
    unresolved_refs: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)


class ImportFileReport:
    """The per-source-file ledger an import fills in as it runs.

    Only items that came from a file get a ledger. The confirm step's
    quick-create controls append an item with no `source_path` at all — on a
    corpus whose workspace holds no container, that control is the only way to
    satisfy the parent rule, so every real import carries one. It is a work
    item, not a source file, and `Source files now in loregarden` is the list
    the operator reads before deleting files in the source repository: an entry
    there that is not a file is a wrong answer to that question. Its edges and
    unresolved refs are still counted — they are the import's, not a file's.
    """

    def __init__(self, items: list[TicketImportItem]) -> None:
        self._files: dict[str, _FileLedger] = {}
        # Items from no file: counted in the totals, never listed as a file.
        self._fileless = _FileLedger(source_path="", source_relative_path="")
        for item in items:
            if not _from_a_file(item):
                self._fileless.expected_items += 1
                continue
            ledger = self._files.setdefault(
                self._key(item),
                _FileLedger(
                    source_path=item.source_path,
                    source_relative_path=display_path(item),
                ),
            )
            ledger.expected_items += 1

    @staticmethod
    def _key(item: TicketImportItem) -> str:
        return item.source_path

    def _ledger(self, item: TicketImportItem) -> _FileLedger:
        if not _from_a_file(item):
            return self._fileless
        return self._files[self._key(item)]

    def record_created(self, item: TicketImportItem, *, ticket_id: str, external_id: str) -> None:
        ledger = self._ledger(item)
        ledger.ticket_ids.append(ticket_id)
        ledger.external_ids.append(external_id)

    def record_edges(self, item: TicketImportItem, *, written: int, expected: int) -> None:
        ledger = self._ledger(item)
        ledger.edges_created += written
        ledger.edges_expected += expected

    def record_unresolved(self, item: TicketImportItem, refs: list[str]) -> None:
        ledger = self._ledger(item)
        path = display_path(item)
        ledger.unresolved_refs.extend(f"{path} → {ref}" for ref in refs)

    def record_failure(self, item: TicketImportItem, reason: str) -> None:
        self._ledger(item).failures.append(reason)

    @property
    def edges_created(self) -> int:
        return self._fileless.edges_created + sum(
            ledger.edges_created for ledger in self._files.values()
        )

    def unresolved_refs(self) -> list[str]:
        refs = [ref for ledger in self._ordered() for ref in ledger.unresolved_refs]
        return refs + list(self._fileless.unresolved_refs)

    def _ordered(self) -> list[_FileLedger]:
        return sorted(
            self._files.values(),
            key=lambda ledger: (ledger.source_relative_path, ledger.source_path),
        )

    def source_files(self) -> list[TicketImportSourceFile]:
        return [
            TicketImportSourceFile(
                source_path=ledger.source_path,
                source_relative_path=ledger.source_relative_path,
                ticket_ids=list(ledger.ticket_ids),
                external_ids=list(ledger.external_ids),
                edges_created=ledger.edges_created,
                unresolved_refs=list(ledger.unresolved_refs),
                complete=_is_complete(ledger),
                incomplete_reason=_incomplete_reason(ledger),
            )
            for ledger in self._ordered()
        ]


def _from_a_file(item: TicketImportItem) -> bool:
    """Whether this item came from a file at all.

    Tested against `source_path`, never the label: `source_label` is free text
    an operator can type, so a label-shaped test is a rule anyone can trip.
    """
    return bool(item.source_path)


def _is_complete(ledger: _FileLedger) -> bool:
    return (
        len(ledger.ticket_ids) == ledger.expected_items
        and ledger.edges_created == ledger.edges_expected
        and not ledger.failures
    )


def _incomplete_reason(ledger: _FileLedger) -> str:
    """One sentence naming what is missing, or `""` when nothing is.

    An `outside_workspace` ref is not missing: nothing here could ever have
    represented it, and it is reported through `unresolved_refs` instead.
    """
    if _is_complete(ledger):
        return ""
    missing_items = ledger.expected_items - len(ledger.ticket_ids)
    parts: list[str] = []
    if missing_items > 0:
        parts.append(f"{missing_items} of {ledger.expected_items} work items were not created")
    missing_edges = ledger.edges_expected - ledger.edges_created
    if missing_edges > 0:
        parts.append(f"{missing_edges} dependency edges were not written")
    if ledger.failures:
        parts.append("; ".join(ledger.failures))
    return ". ".join(parts) or "the file is not fully represented"
