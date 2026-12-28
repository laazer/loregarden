import { chatCaptureUrl } from "../../../api/baxterChatApi";
import { captureUrl } from "../../../api/reviewApi";
import { ReviewShot } from "../../review/ReviewShot";
import { PrimitiveCard } from "./PrimitiveCard";
import type { ReviewShotsPart } from "./types";

/** `review_kit._CAPTURE_ID` and `_TICKET_ID`: the server serves nothing else. */
const CAPTURE_ID = /^[0-9a-f]{32}\.(png|jpg|gif|webp)$/;
const OWNER_ID = /^[0-9a-fA-F-]{8,64}$/;

/** Where the card's captures are served from, or null unless exactly one valid owner is named. */
function captureSource(part: ReviewShotsPart): ((captureId: string) => string) | null {
  const ticketId = part.ticket_id ?? "";
  const chatSessionId = part.chat_session_id ?? "";
  if (Boolean(ticketId) === Boolean(chatSessionId)) return null;
  if (ticketId) return OWNER_ID.test(ticketId) ? (id) => captureUrl(ticketId, id) : null;
  return OWNER_ID.test(chatSessionId) ? (id) => chatCaptureUrl(chatSessionId, id) : null;
}

/**
 * Stored screenshots, shown in the thread that is talking about them: a
 * stage's evidence on a ticket, or an image a chat turn stored for its thread.
 * An agent that only reads an image with its own tools sees it alone; this
 * card is how the operator sees it too.
 */
export function ReviewShotsPrimitive({ part }: { part: ReviewShotsPart }) {
  const shots = Array.isArray(part.shots) ? part.shots : [];
  const source = captureSource(part);
  const valid = source !== null && shots.length > 0
    && shots.every((shot) => CAPTURE_ID.test(shot.capture_id ?? ""));
  return (
    <PrimitiveCard
      kind="review_shots"
      title={part.title ?? "Screenshots"}
      refLine={`${shots.length} captured`}
      error={
        valid
          ? null
          : "These screenshots cannot be shown: the card needs the ticket's id and stored capture ids. Ask the agent to attach the images as evidence and send the card again. In a chat with no ticket, it stores them with loregarden_attach_chat_image."
      }
    >
      {valid && source ? (
        <ul className="review-shots">
          {shots.map((shot) => {
            const src = source(shot.capture_id);
            return <ReviewShot key={src} src={src} caption={shot.caption ?? ""} scene="" />;
          })}
        </ul>
      ) : null}
    </PrimitiveCard>
  );
}
