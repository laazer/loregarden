import type { FileTiming } from "../../api/workspaceMetricsApi";
import { changeTone, fileChange, medianChange, sortFileTimings } from "../workspaceMetrics";

function row(file: string, recent: number | null, previous: number | null): FileTiming {
  return { file, runs: 1, recent_median_seconds: recent, previous_median_seconds: previous, max_seconds: 1 };
}

describe("medianChange", () => {
  it("is the signed percentage the median moved", () => {
    expect(medianChange(545, 468.7)).toBe("+16%");
    expect(medianChange(90, 100)).toBe("−10%");
    expect(medianChange(100.2, 100)).toBe("no change");
  });

  it("is null when either window has nothing to compare", () => {
    expect(medianChange(null, 100)).toBeNull();
    expect(medianChange(100, null)).toBeNull();
    expect(medianChange(100, 0)).toBeNull();
  });

  it("reads slower as the direction to catch", () => {
    expect(changeTone(120, 100)).toBe("slower");
    expect(changeTone(80, 100)).toBe("faster");
    expect(changeTone(100, null)).toBe("flat");
  });
});

describe("sortFileTimings", () => {
  it("puts files with nothing earlier to compare after the rest, slowest first", () => {
    const rows = [row("a.py", 25, null), row("b.py", 212, null), row("c.py", 10, 9)];
    expect(sortFileTimings(rows, "change", true).map((r) => r.file)).toEqual(["c.py", "b.py", "a.py"]);
  });

  const rows = [row("b.py", 10, 9), row("a.py", 30, 10), row("c.py", 50, null)];

  it("puts rows with nothing to compare last, in either direction", () => {
    expect(sortFileTimings(rows, "change", true).map((r) => r.file)).toEqual(["a.py", "b.py", "c.py"]);
    expect(sortFileTimings(rows, "change", false).map((r) => r.file)).toEqual(["b.py", "a.py", "c.py"]);
  });

  it("sorts names alphabetically and numbers by value", () => {
    expect(sortFileTimings(rows, "file", false).map((r) => r.file)).toEqual(["a.py", "b.py", "c.py"]);
    expect(sortFileTimings(rows, "recent", true).map((r) => r.file)).toEqual(["c.py", "a.py", "b.py"]);
  });

  it("formats the change in seconds with its sign", () => {
    expect(fileChange(row("a.py", 30, 10))).toBe("+20.0s");
    expect(fileChange(row("a.py", 8, 10))).toBe("−2.0s");
    expect(fileChange(row("a.py", 8, null))).toBe("—");
  });
});
