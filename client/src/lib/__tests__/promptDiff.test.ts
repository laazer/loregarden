import { promptDiff, type DiffRow } from "../promptDiff";

const text = (words: { text: string }[] | null) => (words ? words.map((word) => word.text).join("") : null);

/** Rebuilds one side from the rows, folds included: a diff that drops a line fails here. */
function side(rows: DiffRow[], which: "before" | "after"): string {
  return rows
    .flatMap((row) => {
      if (row.kind === "same") return [row.text];
      if (row.kind === "fold") return row.lines;
      const line = text(row[which]);
      return line === null ? [] : [line];
    })
    .join("\n");
}

describe("promptDiff", () => {
  it("keeps every line of both texts, in order, whatever changed", () => {
    // A small deterministic generator: enough shapes to hit every branch of the pairing.
    let seed = 7;
    const next = (n: number) => (seed = (seed * 1103515245 + 12345) % 2147483648) % n;
    const vocabulary = ["read the ticket", "read the whole ticket", "never write code", "", "stop", "run the tests once"];
    const make = () => Array.from({ length: 1 + next(14) }, () => vocabulary[next(vocabulary.length)]).join("\n").trim();
    for (let round = 0; round < 400; round++) {
      const before = make();
      const after = make();
      const { rows } = promptDiff(before, after);
      expect(side(rows, "before")).toBe(before);
      expect(side(rows, "after")).toBe(after);
    }
  });

  it("pairs a reworded line with the one it replaced and marks only the words", () => {
    const { rows, removed, added } = promptDiff("Read the ticket first.", "Read the whole ticket first.");
    expect([removed, added]).toEqual([1, 1]);
    expect(rows).toHaveLength(1);
    const [row] = rows;
    if (row.kind !== "changed") throw new Error("expected a changed row");
    expect(row.after?.filter((word) => word.changed).map((word) => word.text.trim())).toEqual(["whole"]);
    expect(row.before?.some((word) => word.changed)).toBe(false);
  });

  it("marks a changed phrase once, spaces included", () => {
    const { rows } = promptDiff("Say it if that is wrong, then stop here.", "Say it if that is wrong, then ask the operator here.");
    const [row] = rows;
    if (row.kind !== "changed") throw new Error("expected a changed row");
    expect(row.after?.filter((word) => word.changed).map((word) => word.text)).toEqual(["ask the operator"]);
  });

  it("shows unlike lines as a removal, then an addition", () => {
    const { rows } = promptDiff("Never write code.", "Quote each criterion.");
    expect(rows.map((row) => row.kind === "changed" && [text(row.before), text(row.after)])).toEqual([
      ["Never write code.", null],
      [null, "Quote each criterion."],
    ]);
  });

  it("folds a run of identical lines and keeps one beside the change", () => {
    const shared = Array.from({ length: 20 }, (_, index) => `line ${index}`);
    const { rows } = promptDiff([...shared, "old"].join("\n"), [...shared, "new"].join("\n"));
    expect(rows.map((row) => (row.kind === "fold" ? `fold ${row.lines.length}` : row.kind))).toEqual([
      "fold 19",
      "same",
      "changed",
      "changed",
    ]);
  });

  it("says nothing changed when only the outer whitespace differs", () => {
    expect(promptDiff("\nA\nB\n", "A\nB")).toMatchObject({ removed: 0, added: 0 });
  });
});
