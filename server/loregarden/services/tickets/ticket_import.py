"""Parse and import tickets from markdown, JSON, and YAML."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

import yaml
from loregarden.models.domain import (
    TicketImportDependencyRef,
    TicketImportItem,
    WorkItemType,
)
from pydantic import TypeAdapter

_MD_TICKET_RE = re.compile(r"^#\s*TICKET:\s*(.+)$", re.MULTILINE | re.IGNORECASE)
_MD_TITLE_RE = re.compile(r"^Title:\s*(.+)$", re.MULTILINE)
_MD_HEADING_RE = re.compile(r"^#\s+(?!TICKET:)(.+)$", re.MULTILINE | re.IGNORECASE)
_MD_TYPE_RE = re.compile(
    r"^(?:Work item type|Work Item Type|Type):\s*(.+)$",
    re.MULTILINE | re.IGNORECASE,
)
_MD_PRIORITY_RE = re.compile(r"^Priority:\s*(\d+)$", re.MULTILINE | re.IGNORECASE)
_MD_MILESTONE_RE = re.compile(r"^Milestone:\s*(.+)$", re.MULTILINE | re.IGNORECASE)
_MD_PARENT_RE = re.compile(
    r"^(?:Parent(?: external id)?|Parent ticket):\s*(.+)$",
    re.MULTILINE | re.IGNORECASE,
)
#: The leading id token of a filename stem (`TC-1.2.3-deep-thing` -> `TC-1.2.3`),
#: anchored so it must be followed by `-` or end the stem. Every dotted segment
#: belongs to the token: stopping at the first dot collides `TC-1.2` with
#: `TC-1.3` under one invented id.
_STEM_ID_RE = re.compile(r"^([A-Za-z]+-\d+(?:\.\d+)*)(?:-|$)")
#: A dependency ref ends at the first ` (`; the rest of the bullet is its label.
#: Not an id-shaped pattern: 42 of the corpus's 82 lines name a multi-word
#: marker (`adam Sprint 1`), which an id regex drops silently.
_DEP_REF_SPLIT = " ("
#: What a file writes under `## Dependencies` to say it has none. Seven of the
#: 56 corpus files write it bare, without a bullet.
_DEP_NONE = "none"


@dataclass(frozen=True)
class ImportSource:
    """One file handed to the parser, and where it came from.

    `source_path` / `source_relative_path` are empty for content posted in a
    request body, which has no path on this machine to record as provenance.
    """

    name: str
    content: str
    source_path: str = ""
    source_relative_path: str = ""


@dataclass
class ParsedImportBatch:
    tickets: list[TicketImportItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _detect_format(name: str, content: str) -> str:
    suffix = PurePath(name).suffix.lower()
    if suffix == ".md":
        return "md"
    if suffix == ".json":
        return "json"
    if suffix in {".yaml", ".yml"}:
        return "yaml"

    stripped = content.lstrip()
    if _MD_TICKET_RE.search(content):
        return "md"
    if stripped.startswith("{") or stripped.startswith("["):
        return "json"
    return "yaml"


def _parse_work_item_type(raw: Any) -> WorkItemType:
    if isinstance(raw, WorkItemType):
        return raw
    text = str(raw or "task").strip().lower().replace("-", "_").replace(" ", "_")
    try:
        return WorkItemType(text)
    except ValueError as exc:
        raise ValueError(f"Unknown work item type: {raw}") from exc


def _strip_bullet(line: str) -> str:
    """The one bullet rule, shared by every list section of a markdown ticket.

    A second stripping rule is the drift the inherited learnings name: two
    sections of the same file would disagree about `* `.
    """
    cleaned = line.strip()
    if cleaned.startswith("- ") or cleaned.startswith("* "):
        return cleaned[2:].strip()
    return cleaned


def _is_bullet(line: str) -> bool:
    cleaned = line.strip()
    return cleaned.startswith("- ") or cleaned.startswith("* ")


def _split_dependency_bullet(bullet: str) -> tuple[str, str]:
    """`- <ref> (<label>)` -> `(ref, label)`; no parenthetical -> `label=""`.

    Splits on the FIRST ` (` only, so a label carrying its own parenthetical
    (`model (JSONB) fields`) survives, and a `(` with no leading space is part
    of the ref rather than a second spelling of the boundary.
    """
    ref, separator, label = bullet.partition(_DEP_REF_SPLIT)
    if not separator:
        return bullet.strip(), ""
    return ref.strip(), label.strip().removesuffix(")").strip()


def parse_dependency_section(section: str) -> list[TicketImportDependencyRef]:
    """One entry per bullet under `## Dependencies`, in source order.

    A `None`-only section — bare or bulleted — and an absent section are the
    same answer, `[]`. Reading every non-blank line instead of the bullets
    yields a ref called `None` and reports 83 dependency lines where the corpus
    has 82.
    """
    refs: list[TicketImportDependencyRef] = []
    for line in section.splitlines():
        if not _is_bullet(line):
            continue
        bullet = _strip_bullet(line)
        if not bullet or bullet.lower() == _DEP_NONE:
            continue
        ref, label = _split_dependency_bullet(bullet)
        if ref:
            refs.append(TicketImportDependencyRef(ref=ref, label=label))
    return refs


def external_id_from_stem(name: str) -> str:
    """The leading id token of a filename stem, or `""` where there is none.

    0 of the 56 corpus files carry `# TICKET:`; the id lives in the filename.
    The rule is anchored, so `sample.md` and `ticket.md` keep today's `""` and
    two `ticket.md` files under different directories cannot newly collide.
    """
    match = _STEM_ID_RE.match(PurePath(name).stem)
    return match.group(1) if match else ""


def _body_below_h1(content: str) -> str:
    """Everything after the H1 line, verbatim.

    The description fallback: it is what preserves Context, Scope, the three
    prompts, the DoD *and the dependency lines* as written, which is the only
    thing that keeps all 42 foreign markers in the stored description.
    """
    heading = _MD_HEADING_RE.search(content)
    if not heading:
        return ""
    return content[heading.end() :].strip()


def _normalize_acceptance_criteria(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        return [stripped for line in raw.splitlines() if (stripped := _strip_bullet(line))]
    return []


def _extract_md_section(content: str, heading: str) -> str:
    pattern = re.compile(
        rf"^##\s*{re.escape(heading)}\s*$",
        re.MULTILINE | re.IGNORECASE,
    )
    match = pattern.search(content)
    if not match:
        return ""
    start = match.end()
    rest = content[start:]
    end_match = re.search(r"^---\s*$|^##\s+", rest, re.MULTILINE)
    body = rest[: end_match.start()] if end_match else rest
    return body.strip()


def _parse_markdown_ticket(
    content: str,
    *,
    source_label: str,
    source_path: str = "",
    source_relative_path: str = "",
) -> TicketImportItem:
    ticket_match = _MD_TICKET_RE.search(content)
    title_match = _MD_TITLE_RE.search(content)
    heading_match = _MD_HEADING_RE.search(content)
    title_section = _extract_md_section(content, "Title")
    if not title_match and not heading_match and not title_section:
        raise ValueError("Markdown ticket is missing a Title: line")

    # `# TICKET: <id>` still wins, so no existing md import changes behaviour;
    # the filename is the fallback the corpus actually needs (R2).
    external_id = (
        ticket_match.group(1).strip() if ticket_match else external_id_from_stem(source_label)
    )
    if title_match:
        title = title_match.group(1).strip()
    elif heading_match:
        title = heading_match.group(1).strip()
    else:
        title = title_section
    if not title:
        raise ValueError("Markdown ticket title is empty")

    work_item_type = WorkItemType.TASK
    type_match = _MD_TYPE_RE.search(content)
    if type_match:
        work_item_type = _parse_work_item_type(type_match.group(1))

    priority = 3
    priority_match = _MD_PRIORITY_RE.search(content)
    if priority_match:
        priority = int(priority_match.group(1))

    milestone = ""
    milestone_match = _MD_MILESTONE_RE.search(content)
    if milestone_match:
        milestone = milestone_match.group(1).strip()

    parent_external_id = ""
    parent_match = _MD_PARENT_RE.search(content)
    if parent_match:
        parent_external_id = parent_match.group(1).strip()

    description = _extract_md_section(content, "Description") or _body_below_h1(content)
    acceptance_criteria = _normalize_acceptance_criteria(
        _extract_md_section(content, "Acceptance Criteria")
    )
    depends_on = parse_dependency_section(_extract_md_section(content, "Dependencies"))

    return TicketImportItem(
        title=title,
        work_item_type=work_item_type,
        description=description,
        acceptance_criteria=acceptance_criteria,
        priority=priority,
        milestone=milestone,
        external_id=external_id,
        parent_external_id=parent_external_id,
        source_format="md",
        source_label=source_label,
        preview_markdown=content.strip(),
        source_path=source_path,
        source_relative_path=source_relative_path,
        depends_on=depends_on,
    )


#: `depends_on` as a structured format may write it: a list of bare refs, of
#: `{ref, label}` objects, or of both. Validated as a model rather than walked
#: with hand-rolled shape checks; a malformed entry raises, and
#: `parse_import_file` turns that into this file's parse error rather than
#: dropping the line.
_DEPENDS_ON_ADAPTER = TypeAdapter(list[TicketImportDependencyRef])


def _coerce_depends_on(raw: Any) -> list[TicketImportDependencyRef]:
    if raw is None:
        return []
    return [ref for ref in _DEPENDS_ON_ADAPTER.validate_python(raw) if ref.ref.strip()]


def _coerce_ticket_dict(
    raw: dict[str, Any],
    *,
    source_label: str,
    source_format: str,
    source_path: str = "",
    source_relative_path: str = "",
) -> TicketImportItem:
    title = str(raw.get("title") or raw.get("name") or "").strip()
    if not title:
        raise ValueError("Ticket is missing title")

    work_item_type = _parse_work_item_type(
        raw.get("work_item_type") or raw.get("workItemType") or raw.get("type") or "task"
    )

    parent_ticket_id = raw.get("parent_ticket_id") or raw.get("parentTicketId")
    parent_external_id = (
        raw.get("parent_external_id") or raw.get("parentExternalId") or raw.get("parent")
    )

    return TicketImportItem(
        title=title,
        work_item_type=work_item_type,
        description=str(raw.get("description") or "").strip(),
        acceptance_criteria=_normalize_acceptance_criteria(
            raw.get("acceptance_criteria") or raw.get("acceptanceCriteria")
        ),
        priority=int(raw.get("priority") or 3),
        milestone=str(raw.get("milestone") or "").strip(),
        external_id=str(
            raw.get("external_id") or raw.get("externalId") or raw.get("id") or ""
        ).strip(),
        parent_external_id=str(parent_external_id or "").strip(),
        parent_ticket_id=str(parent_ticket_id).strip() if parent_ticket_id else None,
        source_format=source_format,
        source_label=source_label,
        source_path=source_path,
        source_relative_path=source_relative_path,
        depends_on=_coerce_depends_on(
            raw.get("depends_on") or raw.get("dependsOn") or raw.get("depends_on_external_ids")
        ),
    )


def _parse_structured_payload(
    payload: Any,
    *,
    source_label: str,
    source_format: str,
    source_path: str,
    source_relative_path: str,
) -> list[TicketImportItem]:
    def coerce(raw: dict[str, Any], label: str) -> TicketImportItem:
        return _coerce_ticket_dict(
            raw,
            source_label=label,
            source_format=source_format,
            source_path=source_path,
            source_relative_path=source_relative_path,
        )

    if isinstance(payload, list):
        return [
            coerce(item, f"{source_label}[{index}]")
            for index, item in enumerate(payload)
            if isinstance(item, dict)
        ]

    if not isinstance(payload, dict):
        raise ValueError(f"Expected object or array in {source_label}")

    nested = payload.get("tickets")
    if isinstance(nested, list):
        return [
            coerce(item, f"{source_label}[{index}]")
            for index, item in enumerate(nested)
            if isinstance(item, dict)
        ]

    if "title" in payload or "name" in payload:
        return [coerce(payload, source_label)]

    raise ValueError(f"No tickets found in {source_label}")


def parse_import_file(
    name: str,
    content: str,
    *,
    source_path: str = "",
    source_relative_path: str = "",
) -> ParsedImportBatch:
    batch = ParsedImportBatch()
    source_format = _detect_format(name, content)
    paths = {"source_path": source_path, "source_relative_path": source_relative_path}

    try:
        if source_format == "md":
            batch.tickets.append(_parse_markdown_ticket(content, source_label=name, **paths))
        elif source_format == "json":
            payload = json.loads(content)
            batch.tickets.extend(
                _parse_structured_payload(payload, source_label=name, source_format="json", **paths)
            )
        else:
            payload = yaml.safe_load(content)
            if payload is None:
                raise ValueError("YAML file is empty")
            batch.tickets.extend(
                _parse_structured_payload(payload, source_label=name, source_format="yaml", **paths)
            )
    except Exception as exc:  # noqa: BLE001 - surface parse errors to caller
        batch.errors.append(f"{name}: {exc}")

    return batch


def parse_import_files(sources: list[ImportSource]) -> ParsedImportBatch:
    combined = ParsedImportBatch()
    for source in sources:
        if not source.content.strip():
            combined.errors.append(f"{source.name}: file is empty")
            continue
        parsed = parse_import_file(
            source.name,
            source.content,
            source_path=source.source_path,
            source_relative_path=source.source_relative_path,
        )
        combined.tickets.extend(parsed.tickets)
        combined.errors.extend(parsed.errors)
        combined.warnings.extend(parsed.warnings)
    return combined


def render_import_preview_markdown(item: TicketImportItem, *, workspace_slug: str) -> str:
    if item.preview_markdown.strip():
        return item.preview_markdown.strip()

    ac_lines = "\n".join(f"- {line}" for line in item.acceptance_criteria) or "- None"
    external_id = item.external_id or "pending-id"
    return f"""# TICKET: {external_id}
Title: {item.title}
Project: {workspace_slug}
Work item type: {item.work_item_type.value}

---

## Description
{item.description or "—"}

---

## Acceptance Criteria
{ac_lines}
"""


#: The three outcomes a dependency ref can have, decided once on the server
#: (D1). `in_batch` is checked first: an item of this very batch answers to the
#: ref even though no row holds it yet.
IN_BATCH = "in_batch"
ALREADY_HERE = "already_here"
OUTSIDE_WORKSPACE = "outside_workspace"


def fold_ref(ref: str) -> str:
    """The one spelling every index and every lookup is keyed by.

    `create_ticket` lower-cases a supplied id into `legacy_external_id`
    (ticket_service.py:240), so a case-sensitive match turns all 40 of the
    corpus's in-batch edges into 0 while the import still reports success (X2).
    Folding happens here, never in the parser: the ref is stored verbatim so
    `unresolved_refs` names the spelling the source file actually wrote.
    """
    return ref.strip().lower()


def batch_external_ids(tickets: list[TicketImportItem]) -> set[str]:
    """Every id this batch will answer to, folded."""
    return {fold_ref(item.external_id) for item in tickets if item.external_id.strip()}


def classify_dependency_ref(
    ref: str,
    *,
    in_batch_ids: set[str],
    existing_ids: set[str],
) -> str:
    folded = fold_ref(ref)
    if folded in in_batch_ids:
        return IN_BATCH
    if folded in existing_ids:
        return ALREADY_HERE
    return OUTSIDE_WORKSPACE


@dataclass
class EnrichedImportPreview:
    """What `preview` needs beyond the items themselves.

    A dataclass rather than a widening tuple: the counts are three more answers
    to the Summary's one question, and a 7-tuple is read positionally.
    """

    tickets: list[TicketImportItem]
    by_type: dict[str, int]
    formats: list[str]
    warnings: list[str]
    dependency_line_count: int = 0
    edge_count: int = 0
    outside_workspace_count: int = 0


def enrich_import_preview(
    tickets: list[TicketImportItem],
    *,
    workspace_slug: str,
    existing_ids: set[str] | None = None,
) -> EnrichedImportPreview:
    """Fill in the preview markdown, the warnings, and every ref's resolution.

    Classification lives here because this is the one place that already holds
    the workspace slug and walks every item, so the client counts nothing.
    """
    by_type: dict[str, int] = {}
    formats: set[str] = set()
    warnings: list[str] = []
    enriched: list[TicketImportItem] = []
    known_here = existing_ids or set()
    in_batch_ids = batch_external_ids(tickets)
    counts = {IN_BATCH: 0, ALREADY_HERE: 0, OUTSIDE_WORKSPACE: 0}

    for item in tickets:
        by_type[item.work_item_type.value] = by_type.get(item.work_item_type.value, 0) + 1
        formats.add(item.source_format)
        if (
            item.work_item_type != WorkItemType.MILESTONE
            and not item.parent_ticket_id
            and not item.parent_external_id
        ):
            label = item.source_label or item.title
            warnings.append(f"{label}: missing parent — import will fail unless parent is set")
        preview = item.preview_markdown.strip() or render_import_preview_markdown(
            item, workspace_slug=workspace_slug
        )
        resolved: list[TicketImportDependencyRef] = []
        for dep in item.depends_on:
            resolution = classify_dependency_ref(
                dep.ref, in_batch_ids=in_batch_ids, existing_ids=known_here
            )
            counts[resolution] += 1
            resolved.append(dep.model_copy(update={"resolution": resolution}))
        enriched.append(
            item.model_copy(update={"preview_markdown": preview, "depends_on": resolved})
        )

    return EnrichedImportPreview(
        tickets=enriched,
        by_type=by_type,
        formats=sorted(formats),
        warnings=warnings,
        dependency_line_count=sum(counts.values()),
        edge_count=counts[IN_BATCH] + counts[ALREADY_HERE],
        outside_workspace_count=counts[OUTSIDE_WORKSPACE],
    )


def should_show_import_preview(*, total: int, formats: list[str]) -> bool:
    if total == 0:
        return False
    if total == 1:
        return True
    return len(formats) == 1 and formats[0] == "md"
