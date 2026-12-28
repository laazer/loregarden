import { chatAttachmentUrl } from "./ComposerAttachments";
import type { ChatMessageView } from "./chatUtils";
import type { PrimitiveHistoryEntry } from "./primitiveHistory";

/** Cards that are pictures: screenshots a stage stored, and GIFs. */
const VISUAL_KINDS = new Set(["review_shots", "giphy"]);

/** An image the operator sent with a turn. */
export interface AttachedImage {
  key: string;
  messageId: string;
  name: string;
  url: string;
}

/** One row of the chat half of the Artifacts tab. */
export type ChatArtifactItem =
  | { type: "card"; key: string; entry: PrimitiveHistoryEntry }
  | { type: "image"; key: string; image: AttachedImage };

/** Where a thread's attachments are served from; only Home Baxter threads have one. */
export interface AttachmentSource {
  scope: string;
  sessionId: string;
}

export function isVisualItem(item: ChatArtifactItem): boolean {
  return item.type === "image" || VISUAL_KINDS.has(item.entry.kind);
}

/**
 * Baxter's cards and the operator's images in one list, newest turn first.
 *
 * `entries` is already newest first (`primitiveHistory`); images are placed
 * among them by the turn that carried them, so a screenshot and the picture
 * the operator answered it with sit next to each other.
 */
export function chatArtifactItems(
  messages: readonly ChatMessageView[],
  entries: readonly PrimitiveHistoryEntry[],
  source: AttachmentSource | null,
): ChatArtifactItem[] {
  const position = new Map(messages.map((message, index) => [message.id, index]));
  const items: { at: number; item: ChatArtifactItem }[] = entries.map((entry) => ({
    at: position.get(entry.messageId) ?? -1,
    item: { type: "card", key: entry.key, entry },
  }));
  if (source?.sessionId) {
    messages.forEach((message, index) => {
      for (const attachment of message.attachments ?? []) {
        if (attachment.kind !== "image") continue;
        items.push({
          at: index,
          item: {
            type: "image",
            key: `${message.id}:attachment:${attachment.id}`,
            image: {
              key: attachment.id,
              messageId: message.id,
              name: attachment.name,
              url: chatAttachmentUrl(source.scope, source.sessionId, attachment.id),
            },
          },
        });
      }
    });
  }
  // Stable: two items from one turn keep the order they were listed in.
  return items.sort((a, b) => b.at - a.at).map(({ item }) => item);
}

/** Cards alone, for a list with no images to place among them. */
export function cardItems(entries: readonly PrimitiveHistoryEntry[]): ChatArtifactItem[] {
  return entries.map((entry) => ({ type: "card", key: entry.key, entry }));
}
