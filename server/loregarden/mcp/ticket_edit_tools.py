"""MCP's argument whitelist for `loregarden_update_ticket`.

The edit itself is an operation (`services/operations/ticket_writes.py`); what
stays here is the coercion of an agent's loosely typed arguments into the
operation's fields, which only MCP and the CLI need.
"""

from __future__ import annotations

from typing import Any

from loregarden.core.json_payload import as_list, as_text
from loregarden.mcp.tool_args import (
    coerce_optional_string,
    json_string_list,
    reject_truncated_call,
)

_WORK_MODEL_STRINGS = ("kind", "risk_cause", "risk_effect", "risk_impact")
_WORK_MODEL_BOOLS = ("is_integration_point", "is_theme")
#: `is_conceptual` is a create-time initial value only. Changing it afterwards is the
#: recorded "resolved" moment, which earns a validation reference, a baseline and a
#: domain event, so `loregarden_set_ticket_conceptual` owns it and the update whitelist
#: refuses it rather than dropping it silently.
_CREATE_ONLY_BOOLS = ("is_conceptual",)
_WORK_MODEL_INTS = ("estimate_low_cycles", "estimate_high_cycles")


def normalize_work_model_args(
    args: dict[str, Any], *, coerce_int, coerce_bool, creating: bool
) -> dict[str, Any]:
    """The work-model fields (see `services/piece_model`) an agent named, coerced.

    Shared by `loregarden_create_ticket` and `loregarden_update_ticket`, whose
    whitelists drop any argument they do not list. An unsent field stays out, so
    an update changes only what was sent; `""` is kept, as it blanks a risk part,
    and a bound sent as null is kept, as it clears the estimate.

    `creating` adds the fields only a new ticket may name: an update that names one
    is refused by name, since a dropped argument would answer 200 having changed
    nothing the caller asked for.
    """
    payload: dict[str, Any] = {}
    for field in _WORK_MODEL_STRINGS:
        if args.get(field) is not None:
            payload[field] = coerce_optional_string(args.get(field))
    for field in _WORK_MODEL_INTS:
        if field in args:
            payload[field] = None if args[field] is None else coerce_int(args[field], field=field)
    bools = (*_WORK_MODEL_BOOLS, *_CREATE_ONLY_BOOLS) if creating else _WORK_MODEL_BOOLS
    for field in bools:
        if args.get(field) is not None:
            payload[field] = coerce_bool(args.get(field))
    refuse_archetype_patch(args)
    if not creating:
        refuse_conceptual_patch(args)
    return payload


def refuse_archetype_patch(args: dict[str, Any]) -> None:
    """Refuse any ticket edit that names `archetype`, pointing at the tool that owns it.

    UNCONDITIONAL, unlike `refuse_conceptual_patch`, which is skipped while
    creating: `archetype` is not a create-time value either, because a new
    initiative has no pieces and the choice is deferred until its first one.

    Load-bearing rather than belt-and-braces. `TicketUpdateArgs` is
    `extra="ignore"`, so absence alone silently DROPS the key and answers 200 to
    a write it discarded — which is how the archetype would appear to flip on
    an edit that never touched it.
    """
    if "archetype" in args:
        raise ValueError(
            "archetype cannot be set through a ticket edit: it is chosen from the "
            "initiative's dependency shape the first time it holds a piece and then "
            "frozen, so changing it is an explicit action with a record. Use "
            "loregarden_set_initiative_archetype."
        )


def refuse_conceptual_patch(args: dict[str, Any]) -> None:
    """Refuse an update that names `is_conceptual`, pointing at the tool that owns it."""
    if "is_conceptual" in args:
        raise ValueError(
            "is_conceptual cannot be set through loregarden_update_ticket: clearing it is "
            "the recorded resolved moment and needs a validation reference and a baseline "
            "estimate, and re-setting it needs a written reason. Use "
            "loregarden_set_ticket_conceptual."
        )


def _coerce_paired_list(value: Any, *, field: str, coerce_string_list) -> list[str]:
    """A list whose positions matter: blank and null entries stay, as `""`.

    `acceptance_criterion_ids` pairs with `acceptance_criteria` by position, and a
    blank id means a new criterion. Both lists keep their blanks until
    `criterion_ids.ids_for_normalized` has paired them; dropping them from one
    alone shifts or miscounts the other. Newline text has no reliable blank
    entry, so it reads as every other list does.
    """
    text = (as_text(value) or "").strip()
    items = json_string_list(text, field=field) if text.startswith("[") else as_list(value)
    if items is None:
        return coerce_string_list(value, field=field)
    return [coerce_optional_string(item) for item in items]


def normalize_update_ticket_args(
    args: dict[str, Any], *, coerce_string, coerce_string_list, coerce_int, coerce_bool
) -> dict:
    """Whitelist for loregarden_update_ticket.

    Every field the tool accepts must be listed here too — an omission drops the
    argument before the handler sees it, which is exactly how acceptance_criteria
    went missing on the HTTP side. The coercers are injected rather than imported
    to keep this module below ``mcp.tools`` in the import graph.
    """
    payload: dict[str, Any] = {
        "ticket_id": coerce_string(args.get("ticket_id"), field="ticket_id"),
    }
    for field in (
        "state",
        "title",
        "description",
        "mode",
        "parent",
        "no_diff_reason",
        "wait_reason",
        "wake_at",
        "waits_for",
        "waits_for_pr",
        "wait_kind",
    ):
        if args.get(field) is not None:
            payload[field] = coerce_string(args.get(field), field=field)
    if "description" in payload:
        # Checked after coercion so the message names the text that will be
        # stored, not the raw argument.
        reject_truncated_call(payload["description"], field="description")
    paired = ("acceptance_criteria", "acceptance_criterion_ids")
    ids_sent = args.get("acceptance_criterion_ids") is not None
    for field in (*paired, "out_of_scope", "tags"):
        if args.get(field) is None:
            continue
        if ids_sent and field in paired:
            payload[field] = _coerce_paired_list(
                args.get(field), field=field, coerce_string_list=coerce_string_list
            )
        else:
            payload[field] = coerce_string_list(args.get(field), field=field)
    if args.get("priority") is not None:
        payload["priority"] = coerce_int(args.get("priority"), field="priority")
    if args.get("expected_revision") is not None:
        # `is not None`, not truthiness: 0 is the revision every freshly created
        # ticket holds, so a falsy check here would drop the token and leave the
        # write unguarded after the caller asked for a guard.
        payload["expected_revision"] = coerce_int(
            args.get("expected_revision"), field="expected_revision"
        )
    if args.get("auto_state") is not None:
        payload["auto_state"] = coerce_bool(args.get("auto_state"))
    payload.update(
        normalize_work_model_args(
            args, coerce_int=coerce_int, coerce_bool=coerce_bool, creating=False
        )
    )
    return payload
