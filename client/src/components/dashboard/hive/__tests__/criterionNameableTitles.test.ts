// lg-hive-office-3496 (verify) — a jest title that is not its own source text
// cannot be named as an acceptance criterion's proof, so the criterion it
// proves can never be settled.
//
// Two matchers have to agree on one `path::"name"` id. The criteria check's
// existence half (server `jest_test_names.jest_titles`) reads the title out of
// the SOURCE, between the quotes and unescaped. The rerun half
// (client/scripts/criterion-jest.cjs) matches the name jest reports at
// RUNTIME, which is the evaluated string literal. A backslash escape in the
// title makes those two spellings differ, and no id passes both: measured at
// 2505708402 on pixiDependencyRemoved.test.ts, the source spelling reruns as
// `missing` and the runtime spelling is `not found`.
//
// The fix is in the title, not in either matcher: write titles with no escape.
import fs from "node:fs";
import path from "node:path";

const TESTS_DIR = __dirname;

/** The first quoted argument of every `it`/`test` call, exactly as the source spells it. */
const TITLE = /\b(?:it|test)(?:\.\w+)*\(\s*(["'])((?:[^\\\n]|\\.)*?)\1/g;

function titlesIn(source: string): string[] {
  return [...source.matchAll(TITLE)].map((match) => match[2]);
}

describe("every hive test title can be named as a criterion's proof", () => {
  it("spells its titles with no backslash escape", () => {
    const offenders: string[] = [];
    for (const name of fs.readdirSync(TESTS_DIR)) {
      if (!/\.(test|spec)\.tsx?$/.test(name)) continue;
      const source = fs.readFileSync(path.join(TESTS_DIR, name), "utf8");
      for (const title of titlesIn(source)) {
        if (title.includes("\\")) offenders.push(`${name}: ${title}`);
      }
    }
    expect(offenders).toEqual([]);
  });
});
