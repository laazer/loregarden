// kept-for: lg-hive-office-2781 - test-design stub; implement stage writes the failure record and toast (spec 0c0bf5b2 R4, design D6)
export interface SpriteLoadFailure {
  key: string;
  url: string;
}

export interface ReportSpriteLoadFailureOptions {
  isDev?: boolean;
}

export function reportSpriteLoadFailure(
  _key: string,
  _url: string,
  _options?: ReportSpriteLoadFailureOptions,
): void {
  throw new Error("reportSpriteLoadFailure is not implemented");
}

export function getSpriteLoadFailures(): readonly SpriteLoadFailure[] {
  throw new Error("getSpriteLoadFailures is not implemented");
}

export function __resetSpriteLoadFailuresForTest(): void {
  // Nothing is recorded yet, so there is nothing to reset.
}
