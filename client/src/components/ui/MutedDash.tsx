/**
 * How this app renders a value that does not exist.
 *
 * A muted em-dash, following the only answer the app already had for the same
 * question (`studio/AgentIndex.tsx`'s rate cell), rather than a second
 * spelling: the reference project prints `N/A`, and two spellings for one
 * state is how "we did not measure this" starts reading as a measurement.
 *
 * The dash carries the reason as its accessible name, because "—" alone tells
 * a screen reader nothing and `title` is unreachable from the keyboard. The
 * `img` role is what makes that name exposed at all — a bare `<span>` is
 * generic, and a generic element does not take a name.
 *
 * It must not draw the eye harder than the measured values beside it, which is
 * what `.studio-index-muted` is for.
 */
export function MutedDash({ reason }: { reason: string }) {
  return (
    <span className="studio-index-muted" role="img" aria-label={reason}>
      —
    </span>
  );
}
