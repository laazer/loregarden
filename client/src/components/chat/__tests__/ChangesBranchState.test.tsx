import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";

import type { ChatBranch } from "../../../api/chatWorkbenchTypes";
import { mergeQueueApi, type PrCycleView } from "../../../api/mergeQueueApi";
import { ChangesBranchState } from "../workbench/ChangesBranchState";

const BRANCH = "chat/env-leak-repro-996a2d7e";

function branch(overrides: Partial<ChatBranch>): ChatBranch {
  return {
    branch: BRANCH,
    parent_branch: "main",
    worktree_path: "/w",
    workspace_slug: "loregarden",
    commits_ahead: 2,
    unpushed_commits: 0,
    ...overrides,
  };
}

function prCycle(pullRequest: PrCycleView["pull_request"]): PrCycleView {
  return { branch: BRANCH, pull_request: pullRequest, entry: null };
}

function renderState(value: ChatBranch) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ChangesBranchState branch={value} />
    </QueryClientProvider>,
  );
}

describe("ChangesBranchState", () => {
  let prCycleSpy: jest.SpyInstance;

  beforeEach(() => {
    prCycleSpy = jest.spyOn(mergeQueueApi, "prCycle");
  });

  afterEach(() => {
    prCycleSpy.mockRestore();
  });

  it("says there is nothing yet, and asks GitHub nothing, for a branch with no commits", () => {
    renderState(branch({ commits_ahead: 0, unpushed_commits: 0 }));

    expect(screen.getByText("No commits yet.")).toBeInTheDocument();
    expect(prCycleSpy).not.toHaveBeenCalled();
  });

  it("names how many commits are not pushed, and that no pull request exists", async () => {
    prCycleSpy.mockResolvedValue(prCycle({ lookup: "none", pull_request: null, error: "" }));

    renderState(branch({ commits_ahead: 2, unpushed_commits: 1 }));

    expect(screen.getByText("1 of 2 commits not pushed")).toBeInTheDocument();
    expect(await screen.findByText("No pull request yet.")).toBeInTheDocument();
    expect(prCycleSpy).toHaveBeenCalledWith("loregarden", BRANCH, null);
  });

  it("links the pull request that carries a pushed branch", async () => {
    prCycleSpy.mockResolvedValue(
      prCycle({
        lookup: "found",
        error: "",
        pull_request: {
          number: 1207,
          url: "https://github.com/o/r/pull/1207",
          title: "agents inherit no server git bindings",
          state: "open",
          is_draft: false,
        } as never,
      }),
    );

    renderState(branch({ commits_ahead: 2, unpushed_commits: 0 }));

    expect(screen.getByText("2 commits, all pushed")).toBeInTheDocument();
    const link = await screen.findByRole("link", { name: /PR #1207/ });
    expect(link).toHaveAttribute("href", "https://github.com/o/r/pull/1207");
    expect(screen.getByText("open")).toBeInTheDocument();
  });

  it("says it could not tell, rather than showing zero, when git could not count", () => {
    renderState(branch({ commits_ahead: null, unpushed_commits: null }));

    expect(screen.getByText("Couldn't read this branch's commits.")).toBeInTheDocument();
    expect(prCycleSpy).not.toHaveBeenCalled();
  });

  it("reports a pull request lookup that failed, with gh's words", async () => {
    prCycleSpy.mockResolvedValue(
      prCycle({ lookup: "failed", pull_request: null, error: "gh: not authenticated" }),
    );

    renderState(branch({ commits_ahead: 1, unpushed_commits: 0 }));

    expect(await screen.findByRole("alert")).toHaveTextContent("gh: not authenticated");
  });
});
