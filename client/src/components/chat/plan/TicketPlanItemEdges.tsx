/**
 * The dependency and relation editor inside the draft modal.
 *
 * The table truncates an edge cell at two refs; this is where the whole list
 * lives, and where the operator fixes one. Two ways in, because a plan's edges
 * point at two different kinds of thing: a picker over the OTHER draft refs,
 * and free text for an existing ticket's external id — 33 of the reference
 * plan's 236 edges point at tickets that predate the plan, and no draft-ref
 * picker can offer those.
 *
 * One component for both kinds so a dependency and a relation are edited the
 * same way; they stay separate lists because `create_ticket`'s `depends_on` and
 * `link_relation`'s `related_to` are separate things.
 */

import { useId, useState } from "react";

import { Button } from "../../ui/Button";
import { Input } from "../../ui/Input";
import { Select } from "../../ui/Select";

import type { TicketStudioDraftItem } from "../../../api/types";

import "./TicketPlanItemEdges.css";

export type DraftEdgeKind = "dependency" | "relation";

const COPY: Record<DraftEdgeKind, { picker: string; byId: string; add: string; remove: string }> = {
  dependency: {
    picker: "Waits for",
    byId: "Add a dependency by id",
    add: "Add dependency",
    remove: "Remove dependency",
  },
  relation: {
    picker: "Relates to",
    byId: "Add a relation by id",
    add: "Add relation",
    remove: "Remove relation",
  },
};

export function TicketPlanItemEdges({
  kind,
  refs,
  options,
  readOnly = false,
  onChange,
}: {
  kind: DraftEdgeKind;
  /** The edges already on the draft item, draft refs and external ids alike. */
  refs: string[];
  /** The other draft items, for the picker. */
  options: TicketStudioDraftItem[];
  readOnly?: boolean;
  onChange: (next: string[]) => void;
}) {
  const copy = COPY[kind];
  const pickerId = useId();
  const byIdId = useId();
  const [typed, setTyped] = useState("");

  // Adding an edge twice would write the same row twice server-side, so the
  // second add is a no-op rather than a refusal: the operator already has what
  // they asked for.
  const add = (target: string) => {
    const next = target.trim();
    if (!next || refs.includes(next)) return;
    onChange([...refs, next]);
  };

  return (
    <div className="modal-field">
      <label className="modal-field-label" htmlFor={pickerId}>
        {copy.picker}
      </label>
      {refs.length > 0 && (
        <ul className="draft-edge-list">
          {refs.map((ref) => (
            <li key={ref} className="draft-edge">
              <span className="draft-edge-ref">{ref}</span>
              {!readOnly && (
                <Button
                  variant="plain"
                  className="draft-edge-remove"
                  aria-label={`${copy.remove} ${ref}`}
                  onClick={() => onChange(refs.filter((kept) => kept !== ref))}
                >
                  ×
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      <Select
        id={pickerId}
        className="btn-secondary filter-select"
        style={{ width: "100%" }}
        value=""
        disabled={readOnly}
        onChange={(event) => add(event.target.value)}
      >
        <option value="">{`Add a ${kind}…`}</option>
        {options.map((option) => (
          <option key={option.ref} value={option.ref}>
            {option.ref} · {option.title}
          </option>
        ))}
      </Select>
      <div className="draft-edge-by-id">
        <label className="modal-field-label" htmlFor={byIdId}>
          {copy.byId}
        </label>
        <Input
          id={byIdId}
          className="btn-secondary filter-select"
          value={typed}
          readOnly={readOnly}
          placeholder="lg-carry-product-820"
          onChange={(event) => setTyped(event.target.value)}
        />
        <Button
          variant="secondary"
          compact
          disabled={readOnly || typed.trim().length === 0}
          onClick={() => {
            add(typed);
            setTyped("");
          }}
        >
          {copy.add}
        </Button>
      </div>
    </div>
  );
}
