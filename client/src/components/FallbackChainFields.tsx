import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { api } from "../api/client";
import type {
  FallbackChainEntry,
  FallbackChainState,
  ProviderUnavailabilityView,
  RuntimeOption,
  RuntimeOptions,
} from "../api/client";
import { CAUSE_LABEL, fallbackChainQueryKey, providerName } from "../lib/providerFallback";
import { formatLocalTimestamp } from "../lib/timestamps";
import { describeError } from "../state/toastStore";
import { codexModelChoices } from "./codexModelChoices";
import { Button } from "./ui/Button";
import { Select } from "./ui/Select";
import { usePolledReadFailure } from "../hooks/usePolledReadFailure";
import { LoadFailed } from "./garden/GardenState";
import "./FallbackChainFields.css";

/** Adapters that are not a provider to fall back to: no opinion, and the stub. */
const NOT_IN_CHAIN = new Set(["default", "local"]);

type DraftRow = FallbackChainEntry & { id: number };

/** Where focus goes after a move or remove re-renders the list. */
type FocusRequest = { selector: string } | null;

function chainAdapters(options: RuntimeOptions): RuntimeOption[] {
  return options.cli_adapters.filter((opt) => !NOT_IN_CHAIN.has(opt.id));
}

function modelOptions(options: RuntimeOptions, adapter: string, saved: string): RuntimeOption[] {
  if (adapter === "claude") return options.claude_models;
  if (adapter === "cursor") return options.cursor_models;
  if (adapter === "codex") return codexModelChoices(options, saved).options;
  const listed = (adapter === "lmstudio" ? options.lmstudio_models : options.opencode_models) ?? [];
  return listed.some((opt) => opt.id === "") ? listed : [{ id: "", label: "Default" }, ...listed];
}

function effortOptions(options: RuntimeOptions, adapter: string): RuntimeOption[] {
  const listed =
    adapter === "claude"
      ? options.claude_efforts
      : adapter === "cursor"
        ? options.cursor_efforts
        : adapter === "lmstudio"
          ? options.lmstudio_efforts
          : adapter === "opencode"
            ? options.opencode_efforts
            : undefined;
  const base = listed ?? [];
  return base.some((opt) => opt.id === "") ? base : [{ id: "", label: "Default" }, ...base];
}

function sameChain(a: FallbackChainEntry[], b: FallbackChainEntry[]): boolean {
  return (
    a.length === b.length &&
    a.every((e, i) => e.adapter === b[i].adapter && e.model === b[i].model && e.effort === b[i].effort)
  );
}

type Badge = "Installed" | "Not installed" | "Sign-in not detected";

function badgeFor(row: DraftRow, options: RuntimeOptions, state: FallbackChainState | undefined): Badge {
  const known = options.cli_adapters.find((opt) => opt.id === row.adapter);
  if (known?.available === false) return "Not installed";
  // Sign-in is probed only for what the server read back; a row added since
  // has no probe yet, and "not detected" there would be a claim with no evidence.
  const status = state?.entries.find((e) => e.adapter === row.adapter);
  if (status?.sign_in_detected === false) return "Sign-in not detected";
  return "Installed";
}

/**
 * A workspace's provider fallback order, and which providers are out right now.
 *
 * Answers "if this workspace's provider runs out or breaks, what does the work
 * run on next?" The order is the data, so it is an ordered list of editable
 * rows (the `GateCommandList` shape), with its own save: the footer's
 * `Save settings` never writes the chain, and this never writes the runtime.
 *
 * Mounted only once `runtimeOptions` has loaded: a row cannot draw its selects
 * without that catalogue, and the tab's own hint covers the wait.
 */
export function FallbackChainFields({
  workspaceSlug,
  options,
  disabled,
  onSavingChange,
}: {
  workspaceSlug: string;
  options: RuntimeOptions;
  /** The modal is busy with another write. */
  disabled: boolean;
  /** Joins this save to the modal's `busy`, which holds Escape, backdrop and close. */
  onSavingChange: (saving: boolean) => void;
}) {
  const qc = useQueryClient();
  const headingId = useId();
  const nextId = useRef(1);
  const listRef = useRef<HTMLOListElement>(null);
  const addRef = useRef<HTMLButtonElement>(null);
  const [focusRequest, setFocusRequest] = useState<FocusRequest>(null);
  const [draft, setDraft] = useState<DraftRow[]>([]);

  const chain = useQuery({
    queryKey: fallbackChainQueryKey(workspaceSlug),
    queryFn: () => api.fallbackChain(workspaceSlug),
    enabled: Boolean(workspaceSlug),
    // The panel draws its own failure, with a retry.
    meta: { suppressErrorToast: true },
  });
  const saved = chain.data?.entries;
  const failure = usePolledReadFailure(chain, workspaceSlug, saved !== undefined).blocking;

  // Reset the draft to what the server holds on load, on a workspace switch,
  // and after a save; a refetch that returns the same order leaves edits alone.
  const savedKey = saved ? JSON.stringify(saved.map(({ adapter, model, effort }) => ({ adapter, model, effort }))) : "";
  useEffect(() => {
    if (!savedKey) return;
    const entries = JSON.parse(savedKey) as FallbackChainEntry[];
    setDraft(entries.map((e) => ({ id: nextId.current++, ...e })));
  }, [workspaceSlug, savedKey]);

  const save = useMutation({
    meta: { errorTitle: "Save fallback order" },
    mutationFn: (entries: FallbackChainEntry[]) => api.setFallbackChain(workspaceSlug, entries),
    onSuccess: (data) => qc.setQueryData(fallbackChainQueryKey(workspaceSlug), data),
  });
  const saving = save.isPending;
  useEffect(() => {
    onSavingChange(saving);
  }, [saving, onSavingChange]);

  useEffect(() => {
    if (!focusRequest) return;
    const target = listRef.current?.querySelector<HTMLElement>(focusRequest.selector);
    (target ?? addRef.current)?.focus();
    setFocusRequest(null);
  }, [focusRequest]);

  const allAdapters = chainAdapters(options);
  const locked = disabled || saving;
  const entries: FallbackChainEntry[] = draft.map(({ adapter, model, effort }) => ({ adapter, model, effort }));
  const dirty = saved !== undefined && !sameChain(entries, saved);
  const full = draft.length >= allAdapters.length;

  const update = (id: number, change: Partial<FallbackChainEntry>) =>
    setDraft((rows) => rows.map((row) => (row.id === id ? { ...row, ...change } : row)));

  const move = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    const next = [...draft];
    [next[index], next[target]] = [next[target], next[index]];
    setDraft(next);
    const edge = target === 0 || target === draft.length - 1;
    const dir = delta < 0 ? "up" : "down";
    // At the edge the pressed button disables; hand focus to its sibling instead.
    const button = edge ? (dir === "up" ? "down" : "up") : dir;
    setFocusRequest({ selector: `[data-row-id="${draft[index].id}"] [data-move="${button}"]` });
  };

  const remove = (index: number) => {
    const neighbour = draft[index + 1] ?? draft[index - 1];
    setDraft(draft.filter((_, i) => i !== index));
    setFocusRequest({ selector: neighbour ? `[data-row-id="${neighbour.id}"] [data-remove]` : "[data-none]" });
  };

  const add = () => {
    const used = new Set(draft.map((row) => row.adapter));
    const free = allAdapters.filter((opt) => !used.has(opt.id));
    const pick = free.find((opt) => opt.available !== false) ?? free[0];
    if (!pick) return;
    const id = nextId.current++;
    setDraft([...draft, { id, adapter: pick.id, model: "", effort: "" }]);
    setFocusRequest({ selector: `[data-row-id="${id}"] select` });
  };

  const saveError = save.error ? describeError(save.error, "Could not save the fallback order") : null;

  if (chain.isPending && !failure) {
    return (
      <section className="fc" aria-labelledby={headingId}>
        <h3 id={headingId} className="modal-section-title">Fallback order</h3>
        <p className="modal-hint" role="status">Checking which providers are available…</p>
      </section>
    );
  }

  if (!chain.data) {
    // No saved order to start from: an editor here would save over a chain it
    // never read. Say so, and offer the read again.
    return (
      <section className="fc" aria-labelledby={headingId}>
        <h3 id={headingId} className="modal-section-title">Fallback order</h3>
        <LoadFailed line what="The fallback order" error={failure?.error} onRetry={chain.refetch} />
      </section>
    );
  }

  return (
    <section className="fc" aria-labelledby={headingId}>
      <h3 id={headingId} className="modal-section-title">Fallback order</h3>
      <p className="modal-hint">Tried in order when a provider is out of quota, missing or not signed in.</p>
      {saveError ? (
        <p className="fc-error" role="alert">
          {saveError}
        </p>
      ) : null}
      {chain.isError ? (
        <p className="fc-error" role="status">
          Could not read which providers are available — the order below is still editable.
        </p>
      ) : null}

      {draft.length === 0 ? (
        <p className="modal-hint fc-empty">
          No fallback order. When this workspace&apos;s provider hits a limit, the stage parks until the
          limit resets, or blocks when the provider names no reset time.
        </p>
      ) : (
        <ol className="fc-rows" ref={listRef}>
          {draft.map((row, index) => (
            <ChainRow
              key={row.id}
              row={row}
              index={index}
              count={draft.length}
              options={options}
              taken={new Set(draft.filter((r) => r.id !== row.id).map((r) => r.adapter))}
              badge={badgeFor(row, options, chain.data)}
              disabled={locked}
              onChange={(change) => update(row.id, change)}
              onMove={(delta) => move(index, delta)}
              onRemove={() => remove(index)}
            />
          ))}
        </ol>
      )}

      <div className="fc-actions">
        <Button variant="secondary" ref={addRef} disabled={locked || full} onClick={add}>
          Add provider
        </Button>
        <Button variant="primary" disabled={locked || !dirty} onClick={() => save.mutate(entries)}>
          {saving ? "Saving fallback order…" : "Save fallback order"}
        </Button>
      </div>
      {full ? <p className="modal-hint">Every installed provider is already in the order.</p> : null}

      <UnavailableNow workspaceSlug={workspaceSlug} marks={chain.data.unavailable} />
    </section>
  );
}

function ChainRow({
  row,
  index,
  count,
  options,
  taken,
  badge,
  disabled,
  onChange,
  onMove,
  onRemove,
}: {
  row: DraftRow;
  index: number;
  count: number;
  options: RuntimeOptions;
  taken: Set<string>;
  badge: Badge;
  disabled: boolean;
  onChange: (change: Partial<FallbackChainEntry>) => void;
  onMove: (delta: -1 | 1) => void;
  onRemove: () => void;
}) {
  const fieldId = useId();
  const name = providerName(row.adapter);
  const models = modelOptions(options, row.adapter, row.model);
  const efforts = effortOptions(options, row.adapter);
  const badgeTone = badge === "Installed" ? "ok" : "warn";

  return (
    <li className="fc-row" data-row-id={row.id}>
      <span className="fc-index" aria-hidden>
        {index + 1}
      </span>
      <div className="fc-field">
        <label className="fc-label" htmlFor={`${fieldId}-provider`}>
          Provider {index + 1}
        </label>
        <Select
          id={`${fieldId}-provider`}
          className="btn-secondary filter-select"
          value={row.adapter}
          disabled={disabled}
          // A model or effort id does not carry over between providers.
          onChange={(e) => onChange({ adapter: e.target.value, model: "", effort: "" })}
        >
          {chainAdapters(options).map((opt) => (
            <option key={opt.id} value={opt.id} disabled={taken.has(opt.id)}>
              {opt.label}
              {opt.available === false ? " (not installed)" : ""}
            </option>
          ))}
        </Select>
      </div>
      <div className="fc-field">
        <label className="fc-label" htmlFor={`${fieldId}-model`}>
          {name} model
        </label>
        <Select
          id={`${fieldId}-model`}
          className="btn-secondary filter-select"
          value={row.model}
          disabled={disabled}
          onChange={(e) => onChange({ model: e.target.value })}
        >
          {models.map((opt) => (
            <option key={opt.id || "default"} value={opt.id}>
              {opt.label}
            </option>
          ))}
        </Select>
      </div>
      <div className="fc-field">
        <label className="fc-label" htmlFor={`${fieldId}-effort`}>
          {name} effort
        </label>
        <Select
          id={`${fieldId}-effort`}
          className="btn-secondary filter-select"
          value={row.effort}
          disabled={disabled || efforts.length <= 1}
          onChange={(e) => onChange({ effort: e.target.value })}
        >
          {efforts.map((opt) => (
            <option key={opt.id || "default"} value={opt.id}>
              {opt.label}
            </option>
          ))}
        </Select>
      </div>
      <span className={`fc-badge fc-badge--${badgeTone}`}>{badge}</span>
      <div className="fc-tools">
        <Button
          variant="plain"
          className="fc-icon-btn"
          data-move="up"
          aria-label={`Move ${name} up`}
          title="Move up"
          disabled={disabled || index === 0}
          onClick={() => onMove(-1)}
        >
          ↑
        </Button>
        <Button
          variant="plain"
          className="fc-icon-btn"
          data-move="down"
          aria-label={`Move ${name} down`}
          title="Move down"
          disabled={disabled || index === count - 1}
          onClick={() => onMove(1)}
        >
          ↓
        </Button>
        <Button
          variant="plain"
          className="fc-icon-btn"
          data-remove
          aria-label={`Remove ${name}`}
          title="Remove"
          disabled={disabled}
          onClick={onRemove}
        >
          ✕
        </Button>
      </div>
    </li>
  );
}

/**
 * "Which provider is out, why, and until when?" Absent when nothing is marked:
 * the rows above already carry availability, and a standing "nothing is
 * unavailable" panel would be noise on the normal case.
 */
function UnavailableNow({ workspaceSlug, marks }: { workspaceSlug: string; marks: ProviderUnavailabilityView[] }) {
  const qc = useQueryClient();
  const headingId = useId();
  const clear = useMutation({
    meta: { errorTitle: "Clear provider mark" },
    mutationFn: (adapter: string) => api.clearProviderUnavailable(workspaceSlug, adapter),
    onSuccess: (data) => qc.setQueryData(fallbackChainQueryKey(workspaceSlug), data),
  });
  if (marks.length === 0) return null;
  const clearing = clear.isPending ? clear.variables : null;

  return (
    <section className="fc-unavailable" aria-labelledby={headingId}>
      <h4 id={headingId} className="fc-subheading">
        Unavailable now
      </h4>
      <ul className="fc-marks">
        {marks.map((mark) => {
          const name = providerName(mark.adapter);
          return (
            <li key={mark.adapter} className="fc-mark">
              <span className="fc-mark-name">{name}</span>
              <span className="fc-mark-text">
                {CAUSE_LABEL[mark.cause]} ·{" "}
                {mark.reset_at ? `until ${formatLocalTimestamp(mark.reset_at)}` : "until someone clears it"}
              </span>
              <Button
                variant="secondary"
                compact
                disabled={clearing === mark.adapter}
                onClick={() => clear.mutate(mark.adapter)}
              >
                {clearing === mark.adapter ? "Clearing…" : `Clear ${name} mark`}
              </Button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
