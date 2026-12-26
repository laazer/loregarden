// kept-for: lg-hive-office-2782 - Machine strip and Hive floor (lg-hive-office-2788) word queue and item states from here
/**
 * One sentence per queue and item state, so the two surfaces that draw the
 * scene say the same thing. Each switch is exhaustive: a new state member fails
 * `tsc -b` here until it has words.
 */

import {
  GROWING_HEAD_WAIT_SECONDS,
  OVERDUE_ITEM_WAIT_SECONDS,
  STALLED_HEAD_WAIT_SECONDS,
} from "./thresholds";
import type { ItemState, QueueState } from "./types";

const minutes = (seconds: number) => `${Math.round(seconds / 60)} min`;

export function describeQueueState(state: QueueState): string {
  switch (state) {
    case "empty":
      return "Nothing waiting and nothing running.";
    case "normal":
      return "Moving.";
    case "growing":
      return `The head has waited ${minutes(GROWING_HEAD_WAIT_SECONDS)} or more, longer than the average wait.`;
    case "full":
      return "Every slot is taken.";
    case "stalled":
      return `The head has waited ${minutes(STALLED_HEAD_WAIT_SECONDS)} or more, longer than any wait on record.`;
    case "retrying":
      return "Something in it is being tried again.";
    case "overflowing":
      return "More waiting than the largest queue on record.";
    case "unavailable":
      return "Could not be read.";
    default: {
      const unreachable: never = state;
      return unreachable;
    }
  }
}

export function describeItemState(state: ItemState): string {
  switch (state) {
    case "queued":
      return "Waiting its turn.";
    case "running":
      return "Running.";
    case "blocked":
      return "Blocked.";
    case "failed":
      return "Failed.";
    case "passed":
      return "Done.";
    case "expedited":
      return "Put ahead of the line.";
    case "overdue":
      return `Waiting ${minutes(OVERDUE_ITEM_WAIT_SECONDS)} or more.`;
    case "unknown":
      return "A status this view does not know.";
    default: {
      const unreachable: never = state;
      return unreachable;
    }
  }
}
