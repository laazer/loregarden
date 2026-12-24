// The grammar itself: one pure function from a piece tree to per-piece visual
// properties. No layout, no geometry, no DOM, no API call, no React.
import type { ConstructionInput, ConstructionPiece, FloatingReason } from "./pieceInput";
import type { StartHold, StartHoldCode } from "../../api/types";
import { UNLABELED_LABEL } from "./pieceInput";
import type { PieceLifecycle } from "./lifecycle";
import { LIFECYCLE_FILL_OPACITY, OUTLINE_OPACITY, derivePieceLifecycle } from "./lifecycle";
import type { VolumeBasis, VolumeRollUp } from "./volume";
import { UNESTIMATED_VOLUME, isEstimated, rollUpVolume } from "./volume";
import { COLOR_SLOT_TOKENS, colorSlotForAssembly } from "./color";

/** Understood-ness of the piece itself. Never a child count, never volume. */
export type PieceResolution = "concept" | "declared" | "defined";

/**
 * Reads `isConceptual` and the piece's OWN estimate bounds and nothing else.
 * The narrow parameter type is the guard: no call site can hand it a tree, so
 * "an assembly with children is more resolved" cannot be added later without
 * changing this signature.
 */
export function resolutionOf(
  piece: Pick<ConstructionPiece, "isConceptual" | "estimateLowCycles" | "estimateHighCycles">,
): PieceResolution {
  if (piece.isConceptual) return "concept";
  return isEstimated(piece) ? "defined" : "declared";
}

/** Last resort, so a held piece always names why it is held. */
export const HELD_REASON_UNNAMED = "Blocked with no reason recorded.";

export interface ConstructionPieceGrammar {
  pieceKey: string;
  ticketExternalId: string;
  label: string;
  parentKey: string | null;
  assemblyKey: string;
  depth: number;
  volume: number;
  volumeBasis: VolumeBasis;
  countedLeafCount: number;
  ownEstimateVolume: number | null;
  expanded: boolean;
  resolution: PieceResolution;
  lifecycle: PieceLifecycle;
  fillOpacity: number;
  strokeOpacity: number;
  outline: "solid" | "dashed";
  fill: "solid" | "hatched";
  colorSlot: number;
  colorToken: string;
  scaffold: boolean;
  abandoned: boolean;
  held: boolean;
  heldReason: string | null;
  floating: boolean;
  floatingReason: FloatingReason | null;
}

/** Every key of `ConstructionPieceGrammar`, in declaration order. */
export const GRAMMAR_PROPERTY_KEYS: readonly (keyof ConstructionPieceGrammar)[] = Object.freeze([
  "pieceKey",
  "ticketExternalId",
  "label",
  "parentKey",
  "assemblyKey",
  "depth",
  "volume",
  "volumeBasis",
  "countedLeafCount",
  "ownEstimateVolume",
  "expanded",
  "resolution",
  "lifecycle",
  "fillOpacity",
  "strokeOpacity",
  "outline",
  "fill",
  "colorSlot",
  "colorToken",
  "scaffold",
  "abandoned",
  "held",
  "heldReason",
  "floating",
  "floatingReason",
] as const);

export interface ConstructionGrammarResult {
  pieces: ConstructionPieceGrammar[];
  byKey: ReadonlyMap<string, ConstructionPieceGrammar>;
  floatingKeys: string[];
  /** The resolved root, or null when none was handed OR none was found. */
  rootKey: string | null;
  /**
   * The `rootKey` that was handed in when it names no piece in the set; null
   * when the root resolved, and null when no root was handed at all.
   *
   * It exists because those last two are different facts with the same
   * `rootKey: null`, and the consequence is not small: over the live-shape tree
   * a resolved root gives 15 assemblies across all 5 colour slots, while an
   * unresolvable one collapses the whole structure to ONE assembly on ONE slot.
   * lg-construction-view-2896 lists this the way it lists `floatingKeys` — a
   * named data defect rather than a silently flattened drawing.
   */
  unresolvedRootKey: string | null;
}

/** The scaffolding kind, drawn differently because it is not the building. */
const SCAFFOLD_KIND = "scaffold";

/** One input piece plus the identity and structure the grammar derived for it. */
interface ResolvedPiece {
  source: ConstructionPiece;
  /** The de-duplicated, never-empty key this piece is emitted and indexed under. */
  key: string;
  /** The resolved parent key, or null when there is no usable parent edge. */
  parentKey: string | null;
  floatingReason: FloatingReason | null;
}

/** `pieceKey` for a piece whose own key is blank, so nothing is anonymous. */
function syntheticKey(index: number): string {
  return `synthetic:${index}`;
}

/**
 * Assigns every piece a non-empty, unique key, preferring its own. A duplicate
 * is suffixed `#2`, `#3`, … in input order rather than collapsing two pieces
 * into one map entry and losing one of them silently.
 */
function assignKeys(pieces: readonly ConstructionPiece[]): string[] {
  const taken = new Set<string>();
  return pieces.map((piece, index) => {
    const own = piece.pieceKey.trim();
    const base = own === "" ? syntheticKey(index) : own;
    if (!taken.has(base)) {
      taken.add(base);
      return base;
    }
    let suffix = 2;
    while (taken.has(`${base}#${suffix}`)) suffix += 1;
    const key = `${base}#${suffix}`;
    taken.add(key);
    return key;
  });
}

/**
 * True when the chain of parent edges from `key` ever repeats a key. Memoised
 * and iterative, because an unbounded ancestor walk is the one input that could
 * make this module throw.
 */
function buildCycleTest(parentEdge: ReadonlyMap<string, string>): (key: string) => boolean {
  const memo = new Map<string, boolean>();
  return function reachesCycle(key: string): boolean {
    const path: string[] = [];
    const seen = new Set<string>();
    let answer = false;
    let current: string | undefined = key;
    while (current !== undefined) {
      const remembered = memo.get(current);
      if (remembered !== undefined) {
        answer = remembered;
        break;
      }
      if (seen.has(current)) {
        answer = true;
        break;
      }
      seen.add(current);
      path.push(current);
      current = parentEdge.get(current);
    }
    for (const visited of path) memo.set(visited, answer);
    return answer;
  };
}

/**
 * The ONE reason a piece floats: the first cause that holds, in this order.
 *
 * The causes fall into two groups, and `rootKey` exempts the named root from the
 * STRUCTURAL group only.
 *
 * STRUCTURAL (`no_parent_in_set`, `parent_missing`, `cycle`) — where the piece
 * sits. The named root is exempt from all three as a PRECONDITION, not as a test
 * inside one branch, because a root cannot be misplaced by definition. This is
 * what `ConstructionInput.rootKey` exists for: a real subtree root's own
 * `parentKey` names its milestone, which sits OUTSIDE the handed set (measured
 * read-only on the live database 2026-12-09: 33 of 129 milestones carry a
 * parent, and all 14 direct assemblies of init-tinkercg-build-1 do), so the
 * exemption must beat `parent_missing` and not only `no_parent_in_set`. Checking
 * it inside the `parentKey === null` branch floated the root of every real
 * subtree.
 *
 * NAMING (`unlabeled`, `no_piece_key`) — whether the piece can be addressed at
 * all. These apply to the root TOO. AC-6 forbids an anonymous brick without
 * qualifying it by position, so a root the grammar can neither label nor name
 * floats like any other piece; exempting it there would emit the one piece every
 * consumer draws first as "(unnamed piece)" with no reason to list it by.
 *
 * A cyclic root is exempt from the `cycle` REASON but its parent edge is still
 * dropped by the caller, so the roll-up and the depth walk stay finite.
 */
function floatingReasonFor(
  source: ConstructionPiece,
  key: string,
  parentResolved: string | null,
  rootKey: string | null,
  reachesCycle: (key: string) => boolean,
): FloatingReason | null {
  if (key !== rootKey) {
    if (source.parentKey === null) return "no_parent_in_set";
    if (parentResolved === null) return "parent_missing";
    if (reachesCycle(key)) return "cycle";
  }
  if (source.label.trim() === "" && source.ticketExternalId.trim() === "") return "unlabeled";
  if (source.pieceKey.trim() === "") return "no_piece_key";
  return null;
}

/** Children before parents, so the roll-up is one pass and input order is free. */
function postOrder(
  keys: readonly string[],
  parentEdge: ReadonlyMap<string, string>,
  childKeys: ReadonlyMap<string, string[]>,
): string[] {
  const order: string[] = [];
  const visited = new Set<string>();
  const walk = (start: string): void => {
    const stack: Array<{ key: string; done: boolean }> = [{ key: start, done: false }];
    while (stack.length > 0) {
      const frame = stack.pop();
      if (frame === undefined) break;
      if (frame.done) {
        order.push(frame.key);
        continue;
      }
      if (visited.has(frame.key)) continue;
      visited.add(frame.key);
      stack.push({ key: frame.key, done: true });
      for (const child of childKeys.get(frame.key) ?? []) {
        stack.push({ key: child, done: false });
      }
    }
  };
  for (const key of keys) {
    if (parentEdge.has(key)) continue;
    walk(key);
  }
  // A key only reachable through a dropped edge is still emitted, never lost.
  for (const key of keys) if (!visited.has(key)) walk(key);
  return order;
}

/**
 * One hold reason, read as an OWN property. `codes` arrives from the server as
 * JSON, so a code naming an inherited property (`constructor`, `toString`)
 * would index a function, slip past a `?? ""` guard and throw on `.trim()` out
 * of a function AC-12 promises is total.
 */
function ownReason(reasons: StartHold["reasons"], code: StartHoldCode): string {
  if (!Object.prototype.hasOwnProperty.call(reasons, code)) return "";
  const reason = reasons[code];
  return typeof reason === "string" ? reason.trim() : "";
}

/** `blockingIssues` first, then the 2853 start hold, then the named constant. */
function heldReasonFor(source: ConstructionPiece): string {
  const blockMessage = source.blockingIssues.trim();
  if (blockMessage !== "") return blockMessage;
  const hold = source.startHold;
  if (hold !== null) {
    const joined = hold.codes
      .map((code) => ownReason(hold.reasons, code))
      .filter((reason) => reason !== "")
      .join(" ");
    if (joined !== "") return joined;
  }
  return HELD_REASON_UNNAMED;
}

/**
 * Total: it throws for no input. An empty piece set returns an empty result,
 * and a piece the grammar cannot classify is RETURNED with `floating` and a
 * reason rather than dropped or thrown on, so no grammar call can land a
 * consumer in an error state.
 */
export function buildConstructionGrammar(input: ConstructionInput): ConstructionGrammarResult {
  const sources = input.pieces;
  const keys = assignKeys(sources);

  // The first piece claiming an original key owns it, so a parent reference
  // resolves to exactly one piece even when a key arrives twice.
  const keyByOriginal = new Map<string, string>();
  sources.forEach((source, index) => {
    const own = source.pieceKey.trim();
    if (own !== "" && !keyByOriginal.has(own)) keyByOriginal.set(own, keys[index]);
  });
  const presentKeys = new Set(keys);
  const requestedRoot = input.rootKey;
  const candidateRoot =
    requestedRoot === null ? null : (keyByOriginal.get(requestedRoot) ?? requestedRoot);
  const rootKey = candidateRoot !== null && presentKeys.has(candidateRoot) ? candidateRoot : null;
  // Asked for a root and got none: a defect to name, not a flattened drawing.
  const unresolvedRootKey = requestedRoot !== null && rootKey === null ? requestedRoot : null;

  const parentResolved = sources.map((source) =>
    source.parentKey === null ? null : (keyByOriginal.get(source.parentKey.trim()) ?? null),
  );

  // A self-parent is kept as an edge on purpose: it is the one-node cycle.
  const chainEdge = new Map<string, string>();
  keys.forEach((key, index) => {
    const parent = parentResolved[index];
    if (parent !== null) chainEdge.set(key, parent);
  });
  const reachesCycle = buildCycleTest(chainEdge);

  const resolved: ResolvedPiece[] = sources.map((source, index) => ({
    source,
    key: keys[index],
    parentKey: parentResolved[index],
    floatingReason: floatingReasonFor(
      source,
      keys[index],
      parentResolved[index],
      rootKey,
      reachesCycle,
    ),
  }));

  // A cyclic chain carries no usable parent edge: dropping it is what keeps the
  // roll-up and the depth walk finite without throwing.
  const parentEdge = new Map<string, string>();
  const childKeys = new Map<string, string[]>();
  for (const piece of resolved) {
    if (piece.parentKey === null || reachesCycle(piece.key)) continue;
    parentEdge.set(piece.key, piece.parentKey);
    const bucket = childKeys.get(piece.parentKey) ?? [];
    bucket.push(piece.key);
    childKeys.set(piece.parentKey, bucket);
  }

  const byKeyResolved = new Map(resolved.map((piece) => [piece.key, piece]));
  const abandoned = new Map(
    resolved.map((piece) => [piece.key, piece.source.state === "wont_do"] as const),
  );

  const rollUps = new Map<string, VolumeRollUp>();
  for (const key of postOrder(keys, parentEdge, childKeys)) {
    const piece = byKeyResolved.get(key);
    if (piece === undefined) continue;
    const counted: VolumeRollUp[] = [];
    for (const child of childKeys.get(key) ?? []) {
      if (abandoned.get(child) === true) continue;
      const childRollUp = rollUps.get(child);
      if (childRollUp !== undefined) counted.push(childRollUp);
    }
    rollUps.set(key, rollUpVolume(piece.source, counted));
  }

  const depths = new Map<string, number>();
  const depthOf = (key: string): number => {
    const chain: string[] = [];
    let current = key;
    let base = 0;
    for (;;) {
      const remembered = depths.get(current);
      if (remembered !== undefined) {
        base = remembered;
        break;
      }
      const piece = byKeyResolved.get(current);
      const parent = parentEdge.get(current);
      if (piece === undefined || piece.floatingReason !== null || current === rootKey) {
        depths.set(current, 0);
        base = 0;
        break;
      }
      if (parent === undefined) {
        depths.set(current, 0);
        base = 0;
        break;
      }
      chain.push(current);
      current = parent;
    }
    for (let i = chain.length - 1; i >= 0; i -= 1) {
      base += 1;
      depths.set(chain[i], base);
    }
    return depths.get(key) ?? 0;
  };

  const assemblies = new Map<string, string>();
  const assemblyOf = (key: string): string => {
    const chain: string[] = [];
    let current = key;
    let answer = key;
    for (;;) {
      const remembered = assemblies.get(current);
      if (remembered !== undefined) {
        answer = remembered;
        break;
      }
      const piece = byKeyResolved.get(current);
      const parent = parentEdge.get(current);
      if (
        piece === undefined ||
        piece.floatingReason !== null ||
        current === rootKey ||
        parent === undefined ||
        parent === rootKey
      ) {
        assemblies.set(current, current);
        answer = current;
        break;
      }
      chain.push(current);
      current = parent;
    }
    for (const member of chain) assemblies.set(member, answer);
    return answer;
  };

  const emitted = resolved.map((piece) => {
    const source = piece.source;
    const rollUp =
      rollUps.get(piece.key) ??
      ({
        volume: UNESTIMATED_VOLUME,
        volumeBasis: "unestimated",
        countedLeafCount: 1,
        ownEstimateVolume: null,
        expanded: false,
      } satisfies VolumeRollUp);
    const lifecycle = derivePieceLifecycle(source);
    const held = source.state === "blocked";
    const assemblyKey = assemblyOf(piece.key);
    const colorSlot = colorSlotForAssembly(assemblyKey);
    const label = source.label.trim() || source.ticketExternalId.trim() || UNLABELED_LABEL;

    const grammar: ConstructionPieceGrammar = {
      pieceKey: piece.key,
      ticketExternalId: source.ticketExternalId,
      label,
      parentKey: piece.parentKey,
      assemblyKey,
      depth: depthOf(piece.key),
      volume: rollUp.volume,
      volumeBasis: rollUp.volumeBasis,
      countedLeafCount: rollUp.countedLeafCount,
      ownEstimateVolume: rollUp.ownEstimateVolume,
      expanded: rollUp.expanded,
      resolution: resolutionOf(source),
      lifecycle,
      fillOpacity: LIFECYCLE_FILL_OPACITY[lifecycle],
      strokeOpacity: OUTLINE_OPACITY,
      outline: source.isConceptual ? "dashed" : "solid",
      fill: rollUp.volumeBasis === "estimated" ? "solid" : "hatched",
      colorSlot,
      colorToken: COLOR_SLOT_TOKENS[colorSlot],
      scaffold: source.kind === SCAFFOLD_KIND,
      abandoned: source.state === "wont_do",
      held,
      heldReason: held ? heldReasonFor(source) : null,
      floating: piece.floatingReason !== null,
      floatingReason: piece.floatingReason,
    };
    return grammar;
  });

  return {
    pieces: emitted,
    byKey: new Map(emitted.map((piece) => [piece.pieceKey, piece])),
    floatingKeys: emitted.filter((piece) => piece.floating).map((piece) => piece.pieceKey),
    rootKey,
    unresolvedRootKey,
  };
}
