/**
 * A body keeps its desk while its run is in the feed.
 *
 * `lg-hive-workplace-900`, requirement **R6**, and criterion 3's named test.
 * The defect this replaces: desks were handed out by a positional cursor over
 * the fold, so one run finishing shifted every later body's desk, and
 * `HiveCssAgent`'s reset on `[agent.id, agent.desk.x, agent.desk.y]` snapped
 * each of them across the office. Stable run ids alone do not fix it.
 *
 * The allocation is a pure function of (previous assignment, current body ids,
 * desk count), so it is testable without rendering anything.
 *
 * Written before the module exists.
 */

import { allocateDesks } from "../deskAllocation";

const SIX = 6;

describe("allocateDesks", () => {
  it("keeps every desk identical across two allocations over the same ids (R6-a)", () => {
    const first = allocateDesks({}, ["A", "B", "C"], SIX);
    const second = allocateDesks(first.indices, ["A", "B", "C"], SIX);

    expect(second.indices).toEqual(first.indices);
  });

  it("gives new runs the lowest free indices, in feed order", () => {
    const { indices } = allocateDesks({}, ["A", "B", "C"], SIX);

    expect(indices).toEqual({ A: 0, B: 1, C: 2 });
  });

  it("frees only the departing run's desk and moves nobody else (R6-b)", () => {
    const first = allocateDesks({}, ["A", "B", "C"], SIX);
    const after = allocateDesks(first.indices, ["A", "C"], SIX);

    expect(after.indices.A).toBe(first.indices.A);
    expect(after.indices.C).toBe(first.indices.C);
    expect(after.indices).not.toHaveProperty("B");
  });

  it("gives a new run the desk the departed one released (R6-c)", () => {
    const first = allocateDesks({}, ["A", "B", "C"], SIX);
    const freed = first.indices.B;
    const after = allocateDesks(allocateDesks(first.indices, ["A", "C"], SIX).indices,
      ["A", "C", "D"], SIX);

    expect(after.indices.D).toBe(freed);
    expect(after.indices.A).toBe(first.indices.A);
    expect(after.indices.C).toBe(first.indices.C);
  });

  it("does not renumber by position when a run leaves from the middle", () => {
    // The mutation this kills: `bodyIds.forEach((id, i) => indices[id] = i)`
    // passes R6-a (two identical reads) and every count assertion, and is
    // exactly the defect — C would move from desk 2 to desk 1.
    const first = allocateDesks({}, ["A", "B", "C"], SIX);
    const after = allocateDesks(first.indices, ["A", "C"], SIX);

    expect(after.indices.C).toBe(2);
  });

  it("keeps a desk across a reordering of the feed", () => {
    // The feed's order decides where a row is drawn, never which desk a body
    // sits at: an `assigned_at` tie breaking the other way must not reseat
    // the office.
    const first = allocateDesks({}, ["A", "B", "C"], SIX);
    const after = allocateDesks(first.indices, ["C", "A", "B"], SIX);

    expect(after.indices).toEqual(first.indices);
  });

  it("is pure: it does not mutate the previous assignment it is given", () => {
    const previous = { A: 0, B: 1 };
    const frozen = { ...previous };

    allocateDesks(previous, ["A"], SIX);

    expect(previous).toEqual(frozen);
  });

  it("drops a stale entry for a run no longer in the feed", () => {
    // Otherwise the map grows forever and the desk a departed run held is
    // never free again — a floor that fills up over a day of uptime.
    const { indices } = allocateDesks({ A: 0, GONE: 1 }, ["A"], SIX);

    expect(indices).toEqual({ A: 0 });
  });

  it("re-seats a run that left and came back, rather than reserving its desk", () => {
    const first = allocateDesks({}, ["A", "B"], SIX);
    const gone = allocateDesks(first.indices, ["B"], SIX);
    const back = allocateDesks(gone.indices, ["B", "A"], SIX);

    expect(back.indices.B).toBe(first.indices.B);
    expect(back.indices.A).toBe(0);
  });

  it("never seats two runs at the same desk", () => {
    const { indices } = allocateDesks({ A: 2, B: 2 }, ["A", "B", "C"], SIX);
    const seats = Object.values(indices);

    expect(new Set(seats).size).toBe(seats.length);
  });

  it("ignores a previous index that is out of range for the current row", () => {
    // `lane_count` is an operator setting and the desk row can shrink (R7-c
    // drops an unreachable seat); a held index past the end must be re-seated,
    // not written to a desk that does not exist.
    const { indices, withoutDesk } = allocateDesks({ A: 9 }, ["A"], 3);

    expect(indices.A).toBeLessThan(3);
    expect(withoutDesk).toEqual([]);
  });

  it("reports the surplus in feed order when there are more runs than desks (R8-a)", () => {
    const ids = Array.from({ length: 15 }, (_, n) => `run-${n}`);

    const { indices, withoutDesk } = allocateDesks({}, ids, 12);

    expect(Object.keys(indices)).toHaveLength(12);
    expect(withoutDesk).toEqual(["run-12", "run-13", "run-14"]);
  });

  it("seats nobody and strands everybody when the row is empty", () => {
    // No `break`, no slice, no truncation anywhere: every run still appears.
    const { indices, withoutDesk } = allocateDesks({}, ["A", "B"], 0);

    expect(indices).toEqual({});
    expect(withoutDesk).toEqual(["A", "B"]);
  });

  it("keeps a seated body seated when a later run is stranded", () => {
    const first = allocateDesks({}, ["A", "B"], 2);
    const after = allocateDesks(first.indices, ["A", "B", "C"], 2);

    expect(after.indices).toEqual(first.indices);
    expect(after.withoutDesk).toEqual(["C"]);
  });

  it("returns an empty allocation for an empty feed", () => {
    expect(allocateDesks({}, [], SIX)).toEqual({ indices: {}, withoutDesk: [] });
  });
});
