// kept-for: lg-hive-office-2869 - test-design typed stub; wired in implement stage
/** Piecewise-linear scene time over wall time; continuous across rate changes. */
export class SceneTimeline {
  constructor(_startWallMs: number, _rate: number) {}

  setRate(_wallMs: number, _rate: number): void {
    throw new Error("SceneTimeline.setRate: not implemented (lg-hive-office-2869)");
  }

  at(_wallMs: number): number {
    throw new Error("SceneTimeline.at: not implemented (lg-hive-office-2869)");
  }
}
