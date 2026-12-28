/**
 * Which desk each body sits at, as a pure function of what it sat at before.
 *
 * `lg-hive-workplace-900`, R6. Desks used to be handed out by a positional
 * cursor over the fold, so one run finishing shifted every later body's desk
 * and `HiveCssAgent`'s reset snapped each of them across the office. Stable run
 * ids alone do not fix that: the allocation itself has to be stable.
 *
 * The rules, in order: a body keeps its desk while its run is in the feed; a
 * departing run frees only its own; a new run takes the lowest free index; and
 * status never moves anybody — blocked and awaiting are marked in place.
 *
 * Nothing is truncated. More bodies than desks is reported as `withoutDesk`, in
 * the feed's order, because a run the operator cannot see is worse than a run
 * standing in the wrong place.
 */

export interface DeskAllocation {
  /** Body id → desk index. Only seated bodies appear. */
  indices: Record<string, number>;
  /** Bodies with no desk, in the feed's order. */
  withoutDesk: string[];
}

export function allocateDesks(
  previous: Readonly<Record<string, number>>,
  bodyIds: readonly string[],
  deskCount: number,
): DeskAllocation {
  const indices: Record<string, number> = {};
  const taken = new Set<number>();
  const needSeat: string[] = [];

  // Pass one: everybody who already had a desk that still exists and is still
  // free keeps it. First claimant in feed order wins a contested index, which
  // only happens when a previous assignment was already inconsistent.
  for (const id of bodyIds) {
    const held = previous[id];
    if (held === undefined || held < 0 || held >= deskCount || taken.has(held)) {
      needSeat.push(id);
      continue;
    }
    indices[id] = held;
    taken.add(held);
  }

  // Pass two: the lowest free index, in feed order, until the row runs out.
  let next = 0;
  const withoutDesk: string[] = [];
  for (const id of needSeat) {
    while (next < deskCount && taken.has(next)) next += 1;
    if (next >= deskCount) {
      withoutDesk.push(id);
      continue;
    }
    indices[id] = next;
    taken.add(next);
  }

  // The surplus is reported in the feed's order, not in the order pass two
  // happened to reach it: the list the operator reads is the feed.
  if (withoutDesk.length > 0) {
    const stranded = new Set(withoutDesk);
    return { indices, withoutDesk: bodyIds.filter((id) => stranded.has(id)) };
  }
  return { indices, withoutDesk };
}
