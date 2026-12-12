import type { DriveLedgerCounts } from "../api/driveTypes";

/** "162 → 164 of 395 on main", or the one count when the turn has not settled. */
export function ledgerDelta(
  before: DriveLedgerCounts | null,
  after: DriveLedgerCounts | null,
): string {
  if (!before && !after) return "ledger not recorded";
  if (!after || !before) {
    const only = (after ?? before) as DriveLedgerCounts;
    return `${only.settled} of ${only.total} on main`;
  }
  if (after.settled === before.settled) return `${after.settled} of ${after.total} on main, unchanged`;
  return `${before.settled} → ${after.settled} of ${after.total} on main`;
}

/** The secondary counts that moved, so a wake that unblocked work reads as progress. */
export function otherChanges(before: DriveLedgerCounts | null, after: DriveLedgerCounts | null): string[] {
  if (!before || !after) return [];
  const changes: string[] = [];
  if (after.off_main !== before.off_main) {
    changes.push(`off main ${before.off_main} → ${after.off_main}`);
  }
  if (after.stuck !== before.stuck) changes.push(`blocked or needs you ${before.stuck} → ${after.stuck}`);
  return changes;
}
