import { SceneTimeline } from "../sceneTime";

describe("SceneTimeline (R1, AC7)", () => {
  it("starts at 0 scene ms and advances 1:1 at rate 1", () => {
    const tl = new SceneTimeline(10_000, 1);
    expect(tl.at(10_000)).toBe(0);
    expect(tl.at(11_500)).toBe(1500);
  });

  it("doubles elapsed scene time at rate 2", () => {
    const tl = new SceneTimeline(10_000, 2);
    expect(tl.at(11_000)).toBe(2000);
  });

  it("is continuous across rate changes", () => {
    const tl = new SceneTimeline(1_000, 1);
    expect(tl.at(2_000)).toBe(1_000);

    tl.setRate(2_000, 2);
    // Exact boundary must not jump.
    expect(tl.at(2_000)).toBe(1_000);
    expect(tl.at(2_500)).toBe(2_000);
  });

  it("adds 0 scene ms across a hidden span (rate 0) and resumes smoothly", () => {
    const tl = new SceneTimeline(5_000, 1);
    expect(tl.at(6_000)).toBe(1_000);

    tl.setRate(6_000, 0);
    expect(tl.at(6_000)).toBe(1_000);
    expect(tl.at(11_000)).toBe(1_000);

    tl.setRate(11_000, 1);
    expect(tl.at(11_000)).toBe(1_000);
    expect(tl.at(12_000)).toBe(2_000);
  });

  // Break-pass: chained rate transitions and idempotent setRate must not drift or jump.
  it("stays exact across chained rate changes and repeated identical rates", () => {
    const tl = new SceneTimeline(0, 1);
    tl.setRate(1_000, 1); // idempotent
    tl.setRate(2_000, 0.5); // scene = 2000
    tl.setRate(4_000, 0); // scene = 2000 + 1000 = 3000
    tl.setRate(9_000, 4); // scene = 3000 + 0 = 3000
    expect(tl.at(9_500)).toBe(5_000);
  });

  // Break-pass: starting hidden (rate 0) keeps scene time at 0 until unhidden.
  it("holds at 0 when initialized at rate 0", () => {
    const tl = new SceneTimeline(1_000, 0);
    expect(tl.at(8_000)).toBe(0);
    tl.setRate(8_000, 1);
    expect(tl.at(9_000)).toBe(1_000);
  });
});
