import type { TicketReviewKit } from "../api/reviewApi";
import { captureUrl } from "../api/reviewApi";
import { ReviewShot } from "./review/ReviewShot";
import "./ApprovalReviewShots.css";

/**
 * The screenshots the stage before a gate captured, on the card that asks for
 * the sign-off. They used to be reachable only from the review page, so a
 * person approving from the inbox or a ticket's chat was asked to judge a
 * picture nobody showed them (blob-sprite-studio-189).
 */
export function ApprovalReviewShots({
  ticketId,
  kit,
}: {
  ticketId: string;
  kit: TicketReviewKit | null | undefined;
}) {
  const shots = kit?.screenshots ?? [];
  if (!ticketId || shots.length === 0) return null;
  return (
    <section className="approval-review-shots" aria-label="Screenshots captured for this review">
      <div className="approval-review-shots-label">Screenshots the review captured ({shots.length})</div>
      <ul className="review-shots">
        {shots.map((shot) => {
          const src = captureUrl(ticketId, shot.capture_id);
          return <ReviewShot key={src} src={src} caption={shot.caption} scene={shot.scene} />;
        })}
      </ul>
    </section>
  );
}
