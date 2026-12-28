import type { CardMark } from "../../lib/livingMap";

const SHAPES: Record<CardMark, string> = {
  // A ticket stub, notched on both sides.
  ticket: "M1.5 3.5 H10.5 V5 A1 1 0 0 0 10.5 7 V8.5 H1.5 V7 A1 1 0 0 0 1.5 5 Z",
  // A short list: a plan's steps.
  plan: "M1.5 3 H2.5 M4 3 H10.5 M1.5 6 H2.5 M4 6 H10.5 M1.5 9 H2.5 M4 9 H8",
  // Three columns of uneven height: a board.
  board: "M1.5 2 H4 V10 H1.5 Z M5 2 H7.5 V7 H5 Z M8.5 2 H10.5 V8.5 H8.5 Z",
  // A plus over a minus: a diff.
  diff: "M3 3.5 H9 M6 0.5 V6.5 M3 9.5 H9",
  // Any other card: a card.
  card: "M2 2.5 H10 V9.5 H2 Z M3.5 5 H8.5",
};

/**
 * The small mark beside a row's state mark naming the card the row carries.
 * Decoration only: the row's screen-reader text already names the card.
 */
export function CardMarkIcon({ mark }: { mark: CardMark }) {
  return (
    <svg className={`living-map-card-mark is-${mark}`} data-card-mark={mark} viewBox="0 0 12 12" width="12" height="12" aria-hidden>
      <path d={SHAPES[mark]} />
    </svg>
  );
}
