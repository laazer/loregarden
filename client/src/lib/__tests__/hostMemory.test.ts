import type { HostMemory } from "../../api/dockerTypes";
import { HEAVY_SWAP_FRACTION, memoryStrain, NEARLY_FULL_FRACTION } from "../hostMemory";

const memory = (overrides: Partial<HostMemory>): HostMemory => ({
  total_mb: 1000,
  used_mb: 500,
  swap_used_mb: 0,
  error: "",
  ...overrides,
});

it.each([
  ["just under both limits", { used_mb: 1000 * NEARLY_FULL_FRACTION - 1, swap_used_mb: 1000 * HEAVY_SWAP_FRACTION - 1 }, null],
  ["at the used limit", { used_mb: 1000 * NEARLY_FULL_FRACTION }, "nearly-full"],
  ["at the swap limit", { swap_used_mb: 1000 * HEAVY_SWAP_FRACTION }, "swapping"],
  ["both, the nearer limit named", { used_mb: 990, swap_used_mb: 990 }, "nearly-full"],
  ["use unread, swap heavy", { used_mb: null, swap_used_mb: 400 }, "swapping"],
  ["nothing read", { total_mb: null, used_mb: null, swap_used_mb: null }, null],
])("%s", (_, overrides, strain) => {
  expect(memoryStrain(memory(overrides))).toBe(strain);
});
