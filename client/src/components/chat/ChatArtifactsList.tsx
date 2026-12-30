import { useState } from "react";

import { PrimitiveSlot } from "./primitives/PrimitiveSlot";
import { renderChatPart } from "./primitives/registry";
import { primitiveKindLabel } from "./primitiveHistory";
import type { AttachedImage, ChatArtifactItem } from "./chatVisuals";
import { replyFor } from "./primitives/replyBinding";
import type { ThreadPrimitiveSubmit } from "./primitives/types";
import { Button } from "../ui/Button";
import { NothingYet } from "../garden/GardenState";

import "./ChatArtifactsList.css";

/**
 * "What has Baxter made in this conversation?" — every card the chat
 * produced (tickets, plans, questions, boards, diffs, screenshots) and every
 * image the operator sent, newest first and drawn in full, so none has to be
 * found by scrolling the thread. Each one leads back to the turn that sent it.
 */
export function ChatArtifactsList({
  items,
  emptyText,
  onShowInChat,
  onSubmit,
}: {
  items: readonly ChatArtifactItem[];
  /** What would be here, and how one gets made: the panel knows which filter is on. */
  emptyText: string;
  onShowInChat: (messageId: string) => void;
  /**
   * A card that asks something (a question, a plan step) answers through the
   * chat, tagged with the message the card came in.
   */
  onSubmit: ThreadPrimitiveSubmit;
}) {
  if (items.length === 0) {
    return <NothingYet line title={emptyText} action={null} />;
  }
  return (
    <ol className="chat-artifacts" aria-label={`${items.length} artifacts in this chat`}>
      {items.map((item) =>
        item.type === "image" ? (
          <AttachedImageItem key={item.key} image={item.image} onShowInChat={onShowInChat} />
        ) : (
          <li key={item.key} className="chat-artifact">
            <ArtifactHead
              kind={primitiveKindLabel(item.entry.kind)}
              label={item.entry.label}
              onShow={() => onShowInChat(item.entry.messageId)}
            />
            <PrimitiveSlot kind={item.entry.part.primitive}>
              {renderChatPart(item.entry.part, item.key, {
                onSubmit: replyFor(onSubmit, item.entry.messageId)(item.entry.part),
                laterUserReply: item.entry.laterUserReply,
              })}
            </PrimitiveSlot>
          </li>
        ),
      )}
    </ol>
  );
}

function ArtifactHead({ kind, label, onShow }: { kind: string; label: string; onShow: () => void }) {
  // A card with no name of its own would only repeat its kind.
  const named = label !== kind;
  return (
    <div className="chat-artifact-head">
      <span className="chat-artifact-kind">{kind}</span>
      <span className="chat-artifact-label" title={label}>
        {named ? label : ""}
      </span>
      <Button
        variant="plain"
        className="chat-artifact-show"
        aria-label={named ? `Show ${kind} ${label} in chat` : `Show this ${label.toLowerCase()} in chat`}
        onClick={onShow}
      >
        Show in chat
      </Button>
    </div>
  );
}

/** An image the operator sent. Its file can be gone while the turn remains; that is said in its place. */
function AttachedImageItem({
  image,
  onShowInChat,
}: {
  image: AttachedImage;
  onShowInChat: (messageId: string) => void;
}) {
  const [missing, setMissing] = useState(false);
  return (
    <li className="chat-artifact">
      <ArtifactHead kind="Your image" label={image.name} onShow={() => onShowInChat(image.messageId)} />
      {missing ? (
        <div className="chat-artifact-missing" role="status">
          <p>{image.name} did not load. If it stays missing, attach it again.</p>
          <Button variant="plain" className="chat-artifact-show" onClick={() => setMissing(false)}>
            Try again
          </Button>
        </div>
      ) : (
        <a
          className="chat-artifact-image-link"
          href={image.url}
          target="_blank"
          rel="noreferrer"
          aria-label={`Open full size: ${image.name}`}
        >
          <img
            className="chat-artifact-image"
            src={image.url}
            alt={image.name}
            loading="lazy"
            onError={() => setMissing(true)}
          />
        </a>
      )}
    </li>
  );
}
