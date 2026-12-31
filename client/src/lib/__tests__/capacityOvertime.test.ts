import { overtimeNote, overtimeTag } from "../capacityLease";
import { lease } from "../../test/dockerFixtures";

const late = { expected_seconds: 2700, over_expected_seconds: 420 };

test("a job within its time, or with none, says nothing", () => {
  expect(overtimeTag(lease({ expected_seconds: 2700 }))).toBeNull();
  expect(overtimeNote(lease())).toBeNull();
});

test("says how far over, and whether anyone chose the time", () => {
  expect(overtimeTag(lease(late))).toBe("7m over");
  expect(overtimeNote(lease(late))).toBe("7m over the 45m it reserved");
  expect(overtimeNote(lease({ ...late, expected_from_history: true }))).toBe("7m over its longest recent run, 45m");
});

test("a run is as late as the work it is doing", () => {
  const run = lease({ holder_kind: "orchestration" });
  const gate = lease({ lease_id: "gate", parent_lease_id: run.lease_id, ...late });
  expect(overtimeTag(run, [gate])).toBe("7m over");
});
