import fs from "node:fs";
import path from "node:path";

// A source walk, not a render: Texture.WHITE must stay absent from every hive
// module whether or not that module can be loaded under jest.
const HIVE_COMPONENTS_DIR = path.resolve(__dirname, "..");

function walkSourceFiles(dir: string): string[] {
  const results: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "__tests__") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkSourceFiles(full));
    } else if (/\.(ts|tsx)$/.test(entry.name)) {
      results.push(full);
    }
  }
  return results;
}

describe("components/dashboard/hive never draws Texture.WHITE (R4, D11)", () => {
  it("walks real source files", () => {
    const files = walkSourceFiles(HIVE_COMPONENTS_DIR).map((f) =>
      path.relative(HIVE_COMPONENTS_DIR, f),
    );
    // A walk that found nothing would pass the assertion below vacuously, so
    // anchor on two files that survive: the shipped CSS renderer and its sprite.
    expect(files).toContain("HiveCssFloor.tsx");
    expect(files).toContain("HiveSprite.tsx");
  });

  it("contains zero occurrences of Texture.WHITE", () => {
    const offenders: string[] = [];
    for (const file of walkSourceFiles(HIVE_COMPONENTS_DIR)) {
      if (fs.readFileSync(file, "utf-8").includes("Texture.WHITE")) {
        offenders.push(path.relative(HIVE_COMPONENTS_DIR, file));
      }
    }
    expect(offenders).toEqual([]);
  });
});
