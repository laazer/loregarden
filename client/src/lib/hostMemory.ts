/**
 * What the machine's memory is doing, from the server's measurement rather than
 * the ledger's bookings. The two part company exactly when it matters: on
 * 2026-12-30 jobs had reserved 12 GB of a 64 GB machine that was out of memory.
 */

import type { HostMemory } from "../api/dockerTypes";

/**
 * Used at or past this share of physical memory is nearly full. "Used" leaves
 * out file cache the system can drop, so what remains is all there is to give.
 */
export const NEARLY_FULL_FRACTION = 0.9;

/**
 * Swap past this share of physical memory is heavy. Some swap is ordinary: a
 * Mac parks idle pages there and leaves them (8 GB of 64 on a healthy
 * afternoon). The out-of-memory machine had 28 GB of 64.
 */
export const HEAVY_SWAP_FRACTION = 0.25;

export type MemoryStrain = "nearly-full" | "swapping";

/** What is wrong with memory, or null when nothing measured says so. */
export function memoryStrain({ total_mb, used_mb, swap_used_mb }: HostMemory): MemoryStrain | null {
  if (total_mb === null) return null;
  if (used_mb !== null && used_mb >= total_mb * NEARLY_FULL_FRACTION) return "nearly-full";
  if (swap_used_mb !== null && swap_used_mb >= total_mb * HEAVY_SWAP_FRACTION) return "swapping";
  return null;
}
