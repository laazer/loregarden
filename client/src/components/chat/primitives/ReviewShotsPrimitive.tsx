import { captureUrl } from "../../../api/reviewApi";
import { ReviewShot } from "../../review/ReviewShot";
import { PrimitiveCard } from "./PrimitiveCard";
import type { ReviewShotsPart } from "./types";

/** `review_kit._CAPTURE_ID` and `_TICKET_ID`: the server serves nothing else. */
const CAPTURE_ID = /^[0-9a-f]{32}\.(png|jpg|gif|webp)$/;
const TICKET_ID = /^[0-9a-fA-F-]{8,64}$/;

/**
 * Screenshots a stage stored for a ticket, shown in the thread that is talking
 * about them. An agent that only reads an image with its own tools sees it
 * alone; this card is how the operator sees it too.
 */
export function ReviewShotsPrimitive({ part }: { part: ReviewShotsPart }) {
  const shots = Array.isArray(part.shots) ? part.shots : [];
  const valid = TICKET_ID.test(part.ticket_id ?? "") && shots.length > 0
    && shots.every((shot) => CAPTURE_ID.test(shot.capture_id ?? ""));
  return (
    <PrimitiveCard
      kind="review_shots"
      title={part.title ?? "Screenshots"}
      refLine={`${shots.length} captured`}
      error={
        valid
          ? null
          : "These screenshots cannot be shown: the card needs the ticket's id and stored capture ids. Ask the agent to attach the images as evidence and send the card again."
      }
    >
      {valid ? (
        <ul className="review-shots">
          {shots.map((shot) => {
            const src = captureUrl(part.ticket_id, shot.capture_id);
            return <ReviewShot key={src} src={src} caption={shot.caption ?? ""} scene="" />;
          })}
        </ul>
      ) : null}
    </PrimitiveCard>
  );
}
