import { asCapturedShots } from "../structuredContent";
import { shotsTitle } from "../shotMedia";

it("names a set by what is in it", () => {
  expect(shotsTitle(["a.png", "b.png"])).toBe("Screenshots");
  expect(shotsTitle(["a.mp4"])).toBe("Video");
  expect(shotsTitle(["a.mp4", "b.png"])).toBe("Screenshots and video");
});

it("reads a stored video as a capture in an artifact's body", () => {
  const capture_id = `${"a".repeat(32)}.mp4`;
  expect(asCapturedShots([{ capture_id, caption: "win", scene: "" }])).toEqual([
    { captureId: capture_id, caption: "win", scene: "" },
  ]);
});
