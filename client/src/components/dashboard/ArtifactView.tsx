import type { TicketDetail } from "../../api/client";
import { InlineCodeDiffReview } from "../InlineCodeDiffReview";
import { TicketPullRequestPanel } from "./TicketPullRequestPanel";
import { NothingYet } from "../garden/GardenState";

/**
 * The Diff and PR tabs. Everything about a ticket's history — runs, errors,
 * stage reports, outputs — moved to `TicketTimeline` and `TicketOutputs`.
 */
export function ArtifactView({
  tab,
  ticket,
  onOpenEditorFile,
  onOpenPr,
  isOpeningPr = false,
  onCommitPush,
  isCommittingPush = false,
}: {
  tab: string;
  ticket?: TicketDetail;
  onOpenEditorFile?: (filePath: string) => void;
  onOpenPr?: () => void;
  isOpeningPr?: boolean;
  onCommitPush?: () => void;
  isCommittingPush?: boolean;
}) {
  if (!ticket) {
    return <NothingYet title="No ticket selected" action={null} />;
  }
  const art = ticket.artifacts ?? {};

  if (tab === "diff") {
    const diff = art.diff;
    if (!diff) {
      return (
        <NothingYet title="No diff captured yet" action={null} />
      );
    }
    return (
      <InlineCodeDiffReview
        ticketId={ticket.id}
        diff={diff}
        diffSummary={{
          files: diff.files,
          range: diff.range,
          add: diff.add,
          del: diff.del,
        }}
        onOpenEditorFile={onOpenEditorFile}
        onCommitPush={onCommitPush}
        isCommittingPush={isCommittingPush}
      />
    );
  }

  if (tab === "pr") {
    return (
      <TicketPullRequestPanel
        ticketId={ticket.id}
        onOpenPr={onOpenPr}
        isOpeningPr={isOpeningPr}
        onCommitPush={onCommitPush}
        isCommittingPush={isCommittingPush}
      />
    );
  }

  return <NothingYet title="No artifacts yet" action={null} />;
}
