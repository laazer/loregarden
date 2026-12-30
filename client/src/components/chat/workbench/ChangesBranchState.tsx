import { useQuery, type UseQueryResult } from "@tanstack/react-query";

import type { ChatBranch } from "../../../api/chatWorkbenchTypes";
import { mergeQueueApi, mergeQueueKeys, type PrCycleView } from "../../../api/mergeQueueApi";
import { LoadFailed, NothingYet } from "../../garden/GardenState";

/** Each read is a `gh` call; a chat's PR changes on the scale of minutes. */
const PR_STALE_MS = 60_000;

const plural = (count: number) => `${count} commit${count === 1 ? "" : "s"}`;

/** Where this chat's commits are: none yet, some not pushed, or all pushed. */
function commitLine(branch: ChatBranch): string {
  const { commits_ahead: ahead, unpushed_commits: unpushed } = branch;
  if (ahead === null || unpushed === null) return "Couldn't read this branch's commits.";
  if (ahead === 0) return "No commits yet.";
  if (unpushed > 0) return `${unpushed} of ${plural(ahead)} not pushed`;
  return `${plural(ahead)}, all pushed`;
}

/**
 * "Is this chat's work published, and where is it?" Commit counts from the
 * snapshot, and the branch's pull request read live, so the operator can open
 * it, or knows there is none to open yet.
 */
export function ChangesBranchState({ branch }: { branch: ChatBranch }) {
  const hasCommits = (branch.commits_ahead ?? 0) > 0;
  const pr = useQuery({
    queryKey: mergeQueueKeys.prCycle(branch.workspace_slug, branch.branch, null),
    queryFn: () => mergeQueueApi.prCycle(branch.workspace_slug, branch.branch, null),
    // A branch with no commits has nothing a pull request could carry.
    enabled: Boolean(branch.workspace_slug) && hasCommits,
    staleTime: PR_STALE_MS,
  });
  const unpushed = (branch.unpushed_commits ?? 0) > 0;

  return (
    <div className="chat-wb-rows">
      <p className={unpushed ? "chat-wb-warn" : "chat-wb-note"}>{commitLine(branch)}</p>
      {hasCommits ? <PullRequestLine pr={pr} /> : null}
    </div>
  );
}

function PullRequestLine({ pr }: { pr: UseQueryResult<PrCycleView> }) {
  if (pr.isPending) return <p className="chat-wb-note">Checking for a pull request…</p>;
  if (pr.isError) {
    return (
      <LoadFailed line what="The pull request" error={pr.error} onRetry={pr.refetch} />
    );
  }
  const read = pr.data.pull_request;
  if (read.lookup === "failed") {
    return (
      <p className="chat-wb-warn" role="alert">
        Couldn't read the pull request: {read.error || "gh gave no reason"}
      </p>
    );
  }
  if (read.lookup === "none" || !read.pull_request) {
    return <NothingYet line title="No pull request yet" action={null} />;
  }
  const found = read.pull_request;
  const state = found.is_draft && found.state === "open" ? "draft" : found.state;
  return (
    <div className="chat-wb-row">
      <a className="chat-wb-row-link" href={found.url} target="_blank" rel="noreferrer">
        PR #{found.number}
        <span className="chat-wb-sub"> · {found.title}</span>
      </a>
      <span className="chat-wb-tag">{state}</span>
    </div>
  );
}

