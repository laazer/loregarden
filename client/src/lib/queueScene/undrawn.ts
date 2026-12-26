// kept-for: lg-hive-office-2782 - Machine page queue strip consumes UNDRAWN_QUEUES
import type { UndrawnQueue } from "./types";

/**
 * Queues a person might expect to see that nothing on this machine measures.
 * Each says what a source would have to serve before it could be drawn, so no
 * renderer draws an invented one. CI runs are not here: they are a merge
 * entry's checks, not a queue.
 */
export const UNDRAWN_QUEUES: readonly UndrawnQueue[] = [
  {
    id: "gpu-jobs",
    label: "GPU jobs",
    needs:
      "a GPU probe (device count, memory, utilisation) and a ledger of GPU claims with waiters, like the host pool's leases",
    why: "the capacity ledger books cpus, memory and lease slots only; nothing claims or measures a GPU",
  },
  {
    id: "docker-pods",
    label: "Docker pods",
    needs:
      "per-container state from a Docker events or `ps` probe, attributed to the lease that started it",
    why: "a lease records its compose project and a running-container count, not each container's state",
  },
  {
    id: "rate-limits",
    label: "Rate limits",
    needs:
      "per-provider remaining, limit and reset, recorded per run from the provider's response headers",
    why: "runs record usage and cost, not the provider's rate-limit headers",
  },
  {
    id: "dead-letters",
    label: "Dead letters",
    needs:
      "a store of messages or jobs that exhausted their retries, with the reason and first-failure time",
    why: "failed runs block their ticket; nothing parks undeliverable work in a separate queue",
  },
  {
    id: "network-queue",
    label: "Network queue",
    needs:
      "outbound request counts in flight and waiting per host, sampled from the HTTP clients that make them",
    why: "no client records requests in flight or waiting",
  },
];
