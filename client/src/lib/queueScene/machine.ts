/**
 * How busy the machine is: a level, not a queue (spec R7). Nothing here feeds a
 * queue's state, and no queue adapter reads what this reads (spec R8).
 *
 * There is no machine-status endpoint: cpu and memory are the capacity ledger's
 * host pool, disk is the disk overview's one volume.
 */

import type { DiskOverview } from "../../api/diskTypes";
import type { DockerCapacityStatus } from "../../api/dockerTypes";
import { unavailableReasonOf } from "./sourceRead";
import type { MachineLevel, ResourceLevel, SourceRead } from "./types";

function level(used: number, total: number, basis: string): ResourceLevel {
  if (total <= 0) return { kind: "unavailable", reason: "no ceiling" };
  return { kind: "level", used, total, fraction: used / total, basis };
}

function unavailable(reason: string): ResourceLevel {
  return { kind: "unavailable", reason };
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
    memory: level(host.in_use.memory_mb, host.ceiling.memory_mb, "booked by leases, not measured"),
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
