/**
 * How busy the machine is: a level, not a queue (spec R7). Nothing here feeds a
 * queue's state, and no queue adapter reads what this reads (spec R8).
 *
 * There is no machine-status endpoint: cpu is the capacity ledger's host pool,
 * memory the measurement served beside it, disk the disk overview's one volume.
 */

import type { DiskOverview } from "../../api/diskTypes";
import type { DockerCapacityStatus, HostMemory } from "../../api/dockerTypes";
import { unavailableReasonOf } from "./sourceRead";
import type { MachineLevel, ResourceLevel, SourceRead } from "./types";

function level(used: number, total: number, basis: string): ResourceLevel {
  if (total <= 0) return { kind: "unavailable", reason: "no ceiling" };
  return { kind: "level", used, total, fraction: used / total, basis };
}

function unavailable(reason: string): ResourceLevel {
  return { kind: "unavailable", reason };
}

/** The same measurement Home's memory bar draws, not what leases booked. */
function memoryLevel({ total_mb, used_mb, error }: HostMemory): ResourceLevel {
  if (total_mb === null || used_mb === null) return unavailable(error || "memory not measured");
  return level(used_mb, total_mb, "measured in use, reserved or not");
}

function hostLevels(read: SourceRead<DockerCapacityStatus>): Pick<MachineLevel, "cpu" | "memory"> {
  const status = read.data;
  if (status === undefined) {
    const reason = unavailableReasonOf(read);
    return { cpu: unavailable(reason), memory: unavailable(reason) };
  }
  if (!status.enabled) {
    return { cpu: unavailable("capacity ledger disabled"), memory: unavailable("capacity ledger disabled") };
  }
  const host = status.host;
  return {
    cpu: level(host.in_use.cpus + host.external_cpus, host.ceiling.cpus, "ledger plus outside load"),
    memory: memoryLevel(host.memory),
  };
}

function diskLevel(read: SourceRead<DiskOverview>): ResourceLevel {
  if (read.data === undefined) return unavailable(unavailableReasonOf(read));
  const volume = read.data.volume;
  return level(volume.used_bytes, volume.total_bytes, "volume");
}

export function machineLevel(
  capacity: SourceRead<DockerCapacityStatus>,
  disk: SourceRead<DiskOverview>,
): MachineLevel {
  return { ...hostLevels(capacity), disk: diskLevel(disk) };
}
