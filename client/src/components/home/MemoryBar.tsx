import type { HostCapacitySummary } from "../../api/dockerTypes";
import { formatMemory } from "../../lib/capacityLease";
import { memoryStrain } from "../../lib/hostMemory";
import { WhyDialog } from "../ui/WhyDialog";
import "./MemoryBar.css";

const STRAIN_WORDS = {
  "nearly-full": "Nearly full: close something to make room",
  swapping: "Swapping heavily: close something to make room",
} as const;

function width(part: number, whole: number) {
  return { width: `${Math.min(100, Math.max(0, (part / whole) * 100))}%` };
}

/**
 * Memory is what the garden is watered with: a channel along it, filled as far
 * as the machine is really using. What jobs reserved is a peg line under the
 * water on the same scale, not a slice of it: a reservation is a promise, and a
 * job may be using less of it or more.
 */
export function MemoryBar({ host }: { host: HostCapacitySummary }) {
  const { total_mb: total, used_mb: used, swap_used_mb: swapped, error } = host.memory;
  const reserved = host.in_use.memory_mb;
  const strain = memoryStrain(host.memory);
  const measured = total !== null && used !== null;
  const inUse = measured ? `${formatMemory(used)} of ${formatMemory(total)} in use` : "Could not be measured";
  const notes = [
    `${formatMemory(reserved)} reserved by jobs`,
    swapped === null ? "swap could not be measured" : swapped > 0 ? `${formatMemory(swapped)} more swapped to disk` : null,
  ].filter((note) => note !== null);
  return (
    <div className="memory-bar" data-strain={strain ?? undefined}>
      <span>Memory</span>
      <span className="memory-bar-channel">
        <span
          className="memory-bar-water"
          data-unmeasured={!measured || undefined}
          role="meter"
          aria-label="Memory"
          aria-valuemin={0}
          aria-valuemax={total ?? undefined}
          aria-valuenow={used ?? undefined}
          aria-valuetext={[inUse, ...notes, strain ? STRAIN_WORDS[strain] : null].filter(Boolean).join(", ")}
        >
          {measured ? <span style={width(used, total)} /> : null}
        </span>
        {total !== null && reserved > 0 ? <span className="memory-bar-reserved" style={width(reserved, total)} /> : null}
      </span>
      <span className="memory-bar-in-use">{inUse}</span>
      <span className="memory-bar-notes">
        {notes.join(" · ")}
        {strain ? <b>{STRAIN_WORDS[strain]}</b> : null}
      </span>
      {error ? (
        <WhyDialog label="Why memory could not be measured" title="Memory could not be measured">
          {error}
        </WhyDialog>
      ) : null}
    </div>
  );
}
