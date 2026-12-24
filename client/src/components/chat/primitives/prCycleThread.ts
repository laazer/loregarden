/**
 * Which PR-cycle cards in a thread a later push replaced.
 *
 * An agent posts a PR-cycle card on every push of a branch, so a thread that
 * pushed one branch twenty times held twenty cards for it, each with its own
 * Repair button for a failure the next push had already moved past. Only the
 * newest card for a branch says where the branch stands; the rest collapse.
 * A card cannot see the cards after it, so the thread works it out and hands
 * the answer down, as it does for re-emitted plans (`agentPlan.ts`).
 */

import { createContext } from "react";

import type { ChatMessageView } from "../chatUtils";
import type { ChatPart, PrCyclePart, UnknownPart } from "./types";

/** Cards are the same branch when they name the same workspace and branch. */
export function prCycleIdentity(part: PrCyclePart): string {
  return `${part.workspace_slug}\u001f${part.branch}`;
}

/**
 * Every PR-cycle part but the last for its branch, in thread order. Keyed by
 * the part object itself: the thread renders those same objects.
 */
export function supersededPrCycleParts(
  messages: readonly ChatMessageView[],
): ReadonlySet<ChatPart | UnknownPart> {
  const latest = new Map<string, ChatPart | UnknownPart>();
  const all: Array<{ identity: string; part: ChatPart | UnknownPart }> = [];
  for (const message of messages) {
    for (const part of message.parts ?? []) {
      if (part.primitive !== "pr_cycle") continue;
      const identity = prCycleIdentity(part as PrCyclePart);
      latest.set(identity, part);
      all.push({ identity, part });
    }
  }
  return new Set(all.filter(({ identity, part }) => latest.get(identity) !== part).map(({ part }) => part));
}

/** The thread's superseded PR-cycle parts; empty where no thread provides one. */
export const SupersededPrCycles = createContext<ReadonlySet<ChatPart | UnknownPart>>(new Set());
