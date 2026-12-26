import type { Approval } from "../../api/chatTypes";
import type { DiskOverview } from "../../api/diskTypes";
import type { DockerCapacityStatus } from "../../api/dockerTypes";
import type { MergeQueueOverview } from "../../api/mergeQueueApi";
import type { WaitingBoard } from "../../api/waitingApi";
import type { QueueLane } from "../queueSocket";

export interface SourceRead<T> {
  readonly data: T | undefined;
  readonly readAt: number | null;
  readonly error: string | null;
}

export interface WorkspaceWaitingBoardRead extends SourceRead<WaitingBoard> {
  readonly workspaceSlug: string;
}

export interface QueueSceneReads {
  readonly lanes: SourceRead<readonly QueueLane[]>;
  readonly capacity: SourceRead<DockerCapacityStatus>;
  readonly merge: SourceRead<MergeQueueOverview>;
  readonly dependencyWaits: readonly WorkspaceWaitingBoardRead[];
  readonly inbox: SourceRead<readonly Approval[]>;
  readonly disk: SourceRead<DiskOverview>;
}

export type QueueState =
  | "empty"
  | "normal"
  | "growing"
  | "full"
  | "stalled"
  | "retrying"
  | "overflowing"
  | "unavailable";

export type ItemState =
  | "queued"
  | "running"
  | "blocked"
  | "failed"
  | "passed"
  | "expedited"
  | "overdue"
  | "unknown";

export type QueueSource =
  | "lanes"
  | "capacity"
  | "merge"
  | "dependency_waits"
  | "inbox";

export type ItemLink =
  | { readonly kind: "ticket"; readonly ticketId: string; readonly externalId: string | null }
  | { readonly kind: "claim"; readonly leaseId: string }
  | { readonly kind: "lane"; readonly slot: number }
  | { readonly kind: "pull_request"; readonly number: number; readonly url: string }
  | { readonly kind: "none"; readonly reason: string };

export interface QueueItem {
  readonly id: string;
  readonly label: string;
  readonly kind: string;
  readonly state: ItemState;
  readonly ageSeconds: number | null;
  readonly links: readonly ItemLink[];
}

export interface QueueHead {
  readonly itemId: string;
  readonly reason: string;
}

export interface DrawableQueue {
  readonly id: string;
  readonly label: string;
  readonly source: QueueSource;
  readonly depth: number | null;
  readonly held: number | null;
  readonly capacity: number | null;
  readonly state: QueueState;
  readonly head: QueueHead | null;
  readonly oldestAgeSeconds: number | null;
  readonly items: readonly QueueItem[];
  readonly itemsTruncated: number;
  readonly readAt: number | null;
  readonly readAgeSeconds: number | null;
  readonly stale: boolean;
  readonly error: string | null;
  readonly unavailableReason: string | null;
  readonly partial: readonly string[];
}

export type ResourceLevel =
  | {
      readonly kind: "level";
      readonly used: number;
      readonly total: number;
      readonly fraction: number;
      readonly basis: string;
    }
  | {
      readonly kind: "unavailable";
      readonly reason: string;
    };

export interface MachineLevel {
  readonly cpu: ResourceLevel;
  readonly memory: ResourceLevel;
  readonly disk: ResourceLevel;
}

export interface UndrawnQueue {
  readonly id: string;
  readonly label: string;
  readonly needs: string;
  readonly why: string;
}

export interface QueueScene {
  readonly queues: readonly DrawableQueue[];
  readonly machine: MachineLevel;
  readonly undrawn: readonly UndrawnQueue[];
}
