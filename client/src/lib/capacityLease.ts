/**
 * How a capacity lease reads in words: what it costs, how it stands, how long
 * it has held or will wait. Shared by the Machine page's board and Home's
 * summary, so the two cannot describe one lease differently.
 */

import type { CapacityShortfall, DockerLeaseRow, HostCapacitySummary } from "../api/dockerTypes";
import { CPUS_PER_SQUARE } from "./gardenPlots";
import { memoryStrain } from "./hostMemory";

export function formatCpus(value: number): string {
  const rounded = Math.round(value * 10) / 10;
  return `${rounded} ${rounded === 1 ? "cpu" : "cpus"}`;
}

export function formatMemory(mb: number): string {
  if (mb >= 1024) return `${Math.round((mb / 1024) * 10) / 10} GB`;
  return `${Math.round(mb)} MB`;
}

export function formatLeases(value: number): string {
  return `${Math.round(value)} ${Math.round(value) === 1 ? "lease" : "leases"}`;
}

export function formatDuration(seconds: number): string {
  if (seconds < 60) return `${Math.max(0, Math.round(seconds))}s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m`;
  return `${Math.round((minutes / 60) * 10) / 10}h`;
}

/**
 * A projected wait, carrying how much it is worth.
 *
 * `≈` is projected from what work like this has actually cost; `≤` is a TTL
 * nobody has beaten yet. Rendering them identically would present a ceiling as
 * a prediction.
 */
export function describeWait(row: DockerLeaseRow): string {
  if (row.estimated_wait_seconds === null) return "wait unknown";
  const amount = formatDuration(row.estimated_wait_seconds);
  return row.estimate_basis === "ttl_bound" ? `starts in ≤ ${amount}` : `starts in ≈ ${amount}`;
}

/**
 * The range the wait is likely to fall in, or null when there is none to state
 * or it is too narrow to read as one.
 */
export function describeLikely(row: DockerLeaseRow): string | null {
  const { estimated_wait_low_seconds: low, estimated_wait_high_seconds: high } = row;
  if (low === null || high === null) return null;
  const [from, to] = [formatDuration(low), formatDuration(high)];
  return from === to ? null : `likely ${from}–${to}`;
}

const POOL_PLACE: Record<CapacityShortfall["pool"], string> = {
  host: "on the machine",
  docker: "in Docker",
};

/**
 * "needs 4 cpus, 3 cpus free on the machine" — the reason the head is not running.
 * When outside load is what took the cpus, it says so, or "0 free" beside a
 * meter showing most of the pool unbooked reads as a bug.
 */
export function describeShortfall(gaps: CapacityShortfall[]): string {
  return gaps
    .map((gap) => {
      const where = POOL_PLACE[gap.pool];
      if (gap.resource === "slots") return `needs a slot, none free ${where}`;
      const format = gap.resource === "cpus" ? formatCpus : formatMemory;
      const free = `needs ${format(gap.needed)}, ${format(gap.free)} free ${where}`;
      return gap.outside_load > 0
        ? `${free} (${formatCpus(gap.outside_load)} busy outside the ledger)`
        : free;
    })
    .join("; ");
}

/** What has to come free before the head of the line starts: "waiting for 2 more cpus". */
export function describeStillNeeded(gaps: readonly CapacityShortfall[]): string | null {
  if (gaps.length === 0) return null;
  const missing = gaps.map((gap) => {
    const where = gap.pool === "docker" ? " in Docker" : "";
    if (gap.resource === "slots") return `a free job slot${where}`;
    const more = gap.needed - gap.free;
    const [amount, unit] = (gap.resource === "cpus" ? formatCpus(more) : formatMemory(more)).split(" ");
    return `${amount} more ${unit}${where}`;
  });
  return `waiting for ${missing.join(" and ")}`;
}

/**
 * A run's standing claim on the machine, which is a different thing from a
 * working lease. One lease per orchestration run is held for the whole run —
 * 17 minutes on average — and for most of that nothing is drawing on it, so
 * drawing it identically to a lease that is running a test suite reports
 * reserved capacity as scarcity.
 */
function isRunParent(row: DockerLeaseRow): boolean {
  return row.holder_kind === "orchestration" && row.parent_lease_id === null;
}

const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1).replace(/[-_]/g, " ");

/**
 * What a job is doing, in a few plain words. The ledger's labels are written by
 * the callers that reserve ("gates implement_to_verify · loregarden"), so each
 * known shape is reworded and anything else is shown as it was written. A run
 * is doing what its agent is doing.
 */
export function jobActivity(row: DockerLeaseRow, children: readonly DockerLeaseRow[] = []): string {
  if (isRunParent(row)) return children.length > 0 ? jobActivity(children[0]) : "Between stages";
  const { what } = row.holder;
  const stage = /^agent run .+ · stage (\S+)/.exec(what);
  if (stage) return `${sentence(stage[1])} agent`;
  const gates = /^gates ([^·]+)/.exec(what)?.[1].trim();
  if (gates) {
    const from = /^(.+)_to_/.exec(gates);
    if (from) return `Checks after ${from[1].replace(/[-_]/g, " ")}`;
    return gates.startsWith("land-verify") ? "Landing checks" : sentence(gates);
  }
  const push = /^pre-push (\S+)$/.exec(what);
  if (push) return `${sentence(push[1].replace(/^py-/, "python-"))} before a push`;
  return what ? what.charAt(0).toUpperCase() + what.slice(1) : "Unlabelled job";
}

/** The branch or checkout a job works in, when it names one. */
export function jobPlace(row: DockerLeaseRow): string | null {
  return row.holder.branch ?? row.holder.worktree;
}

/** Tickets by id, for the title of what a job is working on. */
export type TicketTitles = ReadonlyMap<string, { title: string }>;

/** What a job is for: its ticket's title, else where it works. */
export function jobSubject(row: DockerLeaseRow, titles: TicketTitles): string | null {
  return (row.ticket_id ? titles.get(row.ticket_id)?.title : undefined) ?? jobPlace(row);
}

/** The smallest claim a run makes; less than this is no room for one. */
const LEAST_MEMORY_MB = 512;

/** Whether another job fits, in one sentence; naming what ran out when none does. */
export function describeRoom({ ceiling, available, available_after_load, memory }: HostCapacitySummary): string {
  if (ceiling.cpus <= 0) return "This machine has not been measured yet";
  if (available.leases <= 0) return `Full: all ${ceiling.leases} job slots are taken`;
  // Less than a plot is drawn as none open, so it is not called room either.
  if (available_after_load.cpus < CPUS_PER_SQUARE) return "Full: no CPU to spare";
  if (available.memory_mb < LEAST_MEMORY_MB) return "Full: jobs have reserved all the memory they may";
  // Admission counts reservations only, so a job still starts on a machine out
  // of memory. Calling that "room" is what hid it.
  const strain = memoryStrain(memory);
  if (strain) return `${strain === "nearly-full" ? "Memory is nearly full" : "Memory is swapping heavily"}, but jobs can still start`;
  return `Room for more: ${formatCpus(available_after_load.cpus)} open, ${formatMemory(available.memory_mb)} not reserved`;
}

/** Children still drawing on a lease. A released child draws nothing. */
export function liveChildren(row: DockerLeaseRow, holders: readonly DockerLeaseRow[]): DockerLeaseRow[] {
  return holders.filter(
    (other) => other.parent_lease_id === row.lease_id && other.status !== "released",
  );
}

/**
 * Orphaned and unverified come first: those are facts about what the reaper
 * could NOT account for, and idling either away would hide the one state on
 * this board that needs a person.
 */
export function holderStatus(row: DockerLeaseRow, children: readonly DockerLeaseRow[]): string {
  if (row.status === "orphaned") return "orphaned";
  if (row.last_probe_outcome && row.last_probe_outcome !== "ok") return "unverified";
  if (row.activity?.looks_hung) return "may be hung";
  if (isRunParent(row) && children.length === 0) return "reserved, idle";
  return "holding";
}

/** Which pool a lease draws on, in the reader's words rather than the enum's. */
export function describePool(row: DockerLeaseRow): string {
  if (row.parent_lease_id) return "nested";
  return row.pool === "docker" ? "docker" : "machine";
}

/**
 * What a child booked ahead of the FIFO line: its claim less the part its
 * parent's unlent grant covered. A 1-cpu gate child under a 0.5-cpu run parent
 * books 0.5 ahead of the queue, which is the intended mode on this machine and
 * is stated rather than hidden — a reader adding the cards up should be able to
 * see which half was already paid for.
 */
export function describeChildCost(row: DockerLeaseRow): string {
  const excess = Math.max(0, Math.round((row.cpus - row.covered_cpus) * 10) / 10);
  const cost = formatCpus(row.cpus);
  if (excess === 0) return `${cost}, covered by the parent`;
  return `${cost}, ${formatCpus(excess)} booked ahead of the line`;
}

/** "heavy · 4 cpus · 8 GB" — the footprint once, with what it costs. */
export function describeCost(row: DockerLeaseRow): string {
  return `${row.footprint} · ${formatCpus(row.cpus)} · ${formatMemory(row.memory_mb)}`;
}

/**
 * How long it has held, and until when. A run parent nobody is drawing on has
 * been *idle* for that time rather than running for it, in the same vocabulary
 * the rest of the card uses.
 */
export function holderTiming(row: DockerLeaseRow, idle: boolean): string {
  const expiry =
    row.expires_in_seconds === null ? "no expiry" : `expires in ${formatDuration(row.expires_in_seconds)}`;
  if (row.held_seconds === null) return expiry;
  const verb = idle ? "idle" : "running";
  return `${verb} ${formatDuration(row.held_seconds)} · ${expiry}`;
}

/**
 * The job on this lease that is furthest past its time: the holder itself, or
 * the work a run's standing claim is doing. A run's own claim has no length.
 */
function longestOver(row: DockerLeaseRow, children: readonly DockerLeaseRow[]): DockerLeaseRow | null {
  const over = [row, ...children].filter((lease) => lease.over_expected_seconds !== null);
  over.sort((a, b) => (b.over_expected_seconds ?? 0) - (a.over_expected_seconds ?? 0));
  return over[0] ?? null;
}

/** "12m over", for the drawing, or null for a job within its time. */
export function overtimeTag(row: DockerLeaseRow, children: readonly DockerLeaseRow[] = []): string | null {
  const late = longestOver(row, children);
  return late === null ? null : `${formatDuration(late.over_expected_seconds ?? 0)} over`;
}

/** "12m over the 45m it reserved", or over what its recent runs took. */
export function overtimeNote(row: DockerLeaseRow, children: readonly DockerLeaseRow[] = []): string | null {
  const late = longestOver(row, children);
  if (late === null || late.expected_seconds === null) return null;
  const over = formatDuration(late.over_expected_seconds ?? 0);
  const expected = formatDuration(late.expected_seconds);
  return late.expected_from_history
    ? `${over} over its longest recent run, ${expected}`
    : `${over} over the ${expected} it reserved`;
}

/**
 * The holders that get an entry of their own. A child draws on its parent's
 * grant, so it is drawn inside the parent's entry rather than beside it. A
 * child whose parent is NOT listed keeps its own: that is a ledger fault, and a
 * fault that renders as nothing is never reported.
 */
export function topLevelHolders(holders: readonly DockerLeaseRow[]): DockerLeaseRow[] {
  const listed = new Set(holders.map((row) => row.lease_id));
  return holders.filter((row) => row.parent_lease_id === null || !listed.has(row.parent_lease_id));
}

/**
 * What a holder really takes from the machine: its own claim, plus what its
 * children booked beyond the part it had already paid for.
 */
export function bookedBy(row: DockerLeaseRow, children: readonly DockerLeaseRow[]): { cpus: number; memoryMb: number } {
  return children.reduce(
    (sum, child) => ({
      cpus: sum.cpus + Math.max(0, child.cpus - child.covered_cpus),
      memoryMb: sum.memoryMb + Math.max(0, child.memory_mb - child.covered_memory_mb),
    }),
    { cpus: row.cpus, memoryMb: row.memory_mb },
  );
}

/** What is wrong with a holder, or null for one that is simply working. */
export function holderWarning(row: DockerLeaseRow, status: string): string | null {
  if (row.parent_lease_id !== null) return "nested, but its parent is not listed";
  if (row.activity?.looks_hung) return `may be hung: no CPU or progress for ${formatDuration(row.activity.idle_seconds)}`;
  if (row.last_probe_error) return `${status}: ${row.last_probe_error}`;
  return status === "orphaned" || status === "unverified" ? status : null;
}
