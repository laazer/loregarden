import { Button } from "../ui/Button";

interface FoldToggleProps {
  total: number;
  /** Rows shown while folded. */
  limit: number;
  expanded: boolean;
  onToggle: () => void;
}

/**
 * "Show 113 more" under a list that opens folded. One long section pushed
 * every section after it out of reach: on loregarden the pull requests started
 * 4,158px down (2026-12-21).
 */
export function FoldToggle({ total, limit, expanded, onToggle }: FoldToggleProps) {
  if (total <= limit) return null;
  return (
    <Button variant="plain" className="wsd-more" aria-expanded={expanded} onClick={onToggle}>
      {expanded ? "Show fewer" : `Show ${total - limit} more`}
    </Button>
  );
}
