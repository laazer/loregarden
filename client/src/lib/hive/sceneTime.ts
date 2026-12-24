/** Piecewise-linear scene time over wall time; continuous across rate changes. */
export class SceneTimeline {
  private anchorWallMs: number;
  private anchorSceneMs = 0;
  private rate: number;

  constructor(startWallMs: number, rate: number) {
    this.anchorWallMs = startWallMs;
    this.rate = rate;
  }

  /** From `wallMs` on, scene time advances `rate` scene ms per wall ms. */
  setRate(wallMs: number, rate: number): void {
    this.anchorSceneMs = this.at(wallMs);
    this.anchorWallMs = wallMs;
    this.rate = rate;
  }

  at(wallMs: number): number {
    return this.anchorSceneMs + (wallMs - this.anchorWallMs) * this.rate;
  }
}
