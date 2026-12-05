/**
 * Who changed a learning, and reaching the reason in one click
 * (lg-verdict-outcome-138, AC8–AC11).
 *
 * The defect this covers: `memory_node_versions.superseded_by` used to hold the
 * literal `"agent"`, and the "Last change" line interpolated it straight into
 * prose. Once the column holds a real `agent_runs.id`, that same line would put
 * a 36-character uuid on screen — a dead end, with no way to tell which agent,
 * which stage or which ticket, and nowhere to click. So the server resolves the
 * id to a label and the client renders the label, never the raw value.
 *
 * Three stored forms, three renderings, and only one of them is a control:
 *
 *   | `writer_run_id`      | rendered as            |
 *   |----------------------|------------------------|
 *   | an `agent_runs.id`   | a button opening the run log |
 *   | null (operator)      | plain text             |
 *   | null (unrecorded)    | plain text             |
 *
 * `writer_label` carries the words in every case; the client never decides them,
 * which is why nothing here asserts a label the server did not send.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { api } from "../../../api/client";
import { ApiError } from "../../../api/http";
import type {
  MemoryNode,
  MemoryNodeDetail,
  MemoryNodeVersion,
} from "../../../api/memoryApi";
import type { RunLog } from "../../../api/types";
import { formatLocalTimestamp } from "../../../lib/timestamps";
import { LearningDetail } from "../LearningDetail";

jest.mock("../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

const RUN_ID = "7f2dcc18-3b41-4e2f-9a11-5c0ee9b5d2aa";
const RUN_CODE = "run_cfb833";

const NODE: MemoryNode = {
  id: "node-1",
  title: "SQLite immutable=1 hides the WAL",
  body: "Read the live shard with mode=ro.",
  tags: ["learning"],
  ticket_id: "t-1",
  workspace_slug: "loregarden",
  node_type: "learning",
  created_at: "2026-11-01T10:00:00+00:00",
  updated_at: "2026-12-01T10:00:00+00:00",
  discredited: false,
  aliases: [],
  origin_kind: "agent",
  origin_ref: RUN_ID,
  confidence: { mean: 0.5, lower_bound: 0.2, observations: 0, trusted: false },
};

/** A version row, with the writer fields the server resolved. */
function version(over: Partial<MemoryNodeVersion> = {}): MemoryNodeVersion {
  return {
    version: 1,
    title: NODE.title,
    body: "An earlier wording.",
    discredited: false,
    aliases: [],
    became_current_at: "2026-11-01T10:00:00+00:00",
    superseded_at: "2026-12-01T10:00:00+00:00",
    superseded_by: null,
    change_note: null,
    writer_label: "an unrecorded writer",
    writer_run_id: null,
    ...over,
  };
}

/** The writer form for a change made by a supervised agent run. */
const AGENT_WRITER = version({
  superseded_by: RUN_ID,
  writer_label: `backend_implementer · ${RUN_CODE}`,
  writer_run_id: RUN_ID,
  change_note: "corrected after the re-measure",
});

const OPERATOR_WRITER = version({
  superseded_by: "operator",
  writer_label: "an operator",
  writer_run_id: null,
  change_note: "wrong about journals",
});

function detail(over: Partial<MemoryNodeDetail> = {}): MemoryNodeDetail {
  return {
    ...NODE,
    versions: [],
    ladder: { clean_pass: 0, passed_after_autofix: 0, rerouted: 0, blocked: 0 },
    relations: [
      {
        id: "edge-1",
        relation_type: "supports",
        direction: "out",
        node_id: "node-2",
        title: "A neighbouring learning",
        discredited: false,
      },
    ],
    superseded_by: [],
    ...over,
  };
}

const RUN_LOG: RunLog = {
  id: RUN_ID,
  run_code: RUN_CODE,
  agent_id: "backend_implementer",
  skill_name: "",
  stage_key: "implement",
  status: "completed",
  command: "claude -p",
  adapter: "claude",
  call_lines_expected: true,
  started_at: "2026-12-01T09:00:00+00:00",
  finished_at: "2026-12-01T10:00:00+00:00",
  lines: [{ time: "2026-12-01T09:00:01+00:00", tag: "out", text: "upserting the learning" }],
  live: null,
  stderr: "",
  transport: "file",
  attach_command: "",
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

function renderDetail() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <LearningDetail node={NODE} workspaceSlug="loregarden" onOpen={jest.fn()} />
    </QueryClientProvider>,
  );
}

/** The paragraph the "Last change" heading introduces. */
async function lastChangeLine(): Promise<HTMLElement> {
  const heading = await screen.findByRole("heading", { name: "Last change" });
  const line = heading.nextElementSibling;
  if (!(line instanceof HTMLElement)) throw new Error("no paragraph after the Last change heading");
  return line;
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.runLog.mockResolvedValue(RUN_LOG);
});

// ---------------------------------------------------------------------------
// AC8 — the label is what reaches the screen, never the stored id
// ---------------------------------------------------------------------------

describe("the writer of the last change", () => {
  it("renders the resolved label and never the raw run id", async () => {
    mockApi.memoryNode.mockResolvedValue(detail({ versions: [AGENT_WRITER] }));
    renderDetail();

    const line = await lastChangeLine();
    expect(line).toHaveTextContent(`backend_implementer · ${RUN_CODE}`);
    // The when and the why are unchanged: only who is named changes here.
    expect(line).toHaveTextContent(formatLocalTimestamp(AGENT_WRITER.superseded_at));
    expect(line).toHaveTextContent("corrected after the re-measure");
    // The uuid is addressable — it is the button's target — but it is not words
    // on the screen. A 36-character id in a sentence is the dead end this fixes.
    expect(line.textContent).not.toContain(RUN_ID);
  });

  it("renders an operator's change as the server worded it", async () => {
    mockApi.memoryNode.mockResolvedValue(detail({ versions: [OPERATOR_WRITER] }));
    renderDetail();

    expect(await lastChangeLine()).toHaveTextContent("an operator");
  });

  it("names the newest version's writer, not an earlier one", async () => {
    mockApi.memoryNode.mockResolvedValue(
      detail({ versions: [OPERATOR_WRITER, { ...AGENT_WRITER, version: 2 }] }),
    );
    renderDetail();

    const line = await lastChangeLine();
    expect(line).toHaveTextContent(`backend_implementer · ${RUN_CODE}`);
    expect(line.textContent).not.toContain("an operator");
  });
});

// ---------------------------------------------------------------------------
// AC9 / AC10 — a control only where there is a run to open
// ---------------------------------------------------------------------------

describe("reaching the run behind a change", () => {
  it("renders the writer as a button only for an agent run", async () => {
    mockApi.memoryNode.mockResolvedValue(detail({ versions: [AGENT_WRITER] }));
    renderDetail();

    const line = await lastChangeLine();
    const button = within(line).getByRole("button");
    expect(button.tagName).toBe("BUTTON");
    // The `components/ui` primitive at `variant="plain"`, not a raw <button>:
    // `ui-button-plain` is the class only the primitive adds, and the ts-theme
    // gate rejects a raw one on a changed line.
    expect(button).toHaveClass("ui-button-plain");
    expect(button).toHaveClass("memory-link-button");
    expect(button).toHaveAccessibleName(`Open run log for ${RUN_CODE}`);
    expect(button).toHaveAttribute("aria-haspopup", "dialog");
    expect(button).toHaveAttribute("aria-expanded", "false");
  });

  it.each([
    ["an operator", OPERATOR_WRITER],
    ["an unrecorded writer", version()],
  ])("leaves %s as plain text with nothing to click", async (_label, row) => {
    mockApi.memoryNode.mockResolvedValue(detail({ versions: [row] }));
    renderDetail();

    const line = await lastChangeLine();
    expect(within(line).queryByRole("button")).toBeNull();
  });

  it("opens the run log for that run, and asks for it only once clicked", async () => {
    mockApi.memoryNode.mockResolvedValue(detail({ versions: [AGENT_WRITER] }));
    renderDetail();
    const button = within(await lastChangeLine()).getByRole("button");

    // No per-writer fetch: the label came with the detail response, so nothing
    // is requested until the operator asks for the log itself.
    expect(mockApi.runLog).not.toHaveBeenCalled();

    await userEvent.click(button);

    const dialog = await screen.findByRole("dialog");
    expect(mockApi.runLog).toHaveBeenCalledWith(RUN_ID);
    expect(within(dialog).getByText(RUN_CODE)).toBeInTheDocument();
    expect(button).toHaveAttribute("aria-expanded", "true");
  });

  it("closes on Escape and gives the writer button its focus back", async () => {
    mockApi.memoryNode.mockResolvedValue(detail({ versions: [AGENT_WRITER] }));
    renderDetail();
    const button = within(await lastChangeLine()).getByRole("button");

    await userEvent.click(button);
    await screen.findByRole("dialog");
    await userEvent.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(button).toHaveFocus();
    expect(button).toHaveAttribute("aria-expanded", "false");
  });

  it("sits in tab order after the Relations list", async () => {
    mockApi.memoryNode.mockResolvedValue(detail({ versions: [AGENT_WRITER] }));
    renderDetail();
    const writer = within(await lastChangeLine()).getByRole("button");
    const relation = within(screen.getByRole("list", { name: "Relations" })).getByRole("button");

    // No tabindex anywhere in this section, so document order *is* tab order.
    expect(writer.tabIndex).toBeLessThanOrEqual(0);
    expect(relation.compareDocumentPosition(writer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

// ---------------------------------------------------------------------------
// AC11 — the states, and the ones that must not multiply
// ---------------------------------------------------------------------------

describe("the states around the last change", () => {
  it("says it has never changed when there are no versions", async () => {
    mockApi.memoryNode.mockResolvedValue(detail({ versions: [] }));
    renderDetail();

    // The state every live node is in today, so the common case, not an edge.
    expect(await lastChangeLine()).toHaveTextContent("Never changed since it was written.");
  });

  it("reads a null writer as nobody having said, not as a failure", async () => {
    mockApi.memoryNode.mockResolvedValue(detail({ versions: [version()] }));
    renderDetail();

    const line = await lastChangeLine();
    expect(line).toHaveTextContent("an unrecorded writer");
    expect(line).not.toHaveAttribute("role", "alert");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows one skeleton while the detail loads, and no second spinner", async () => {
    const pending = deferred<MemoryNodeDetail>();
    mockApi.memoryNode.mockReturnValue(pending.promise);
    renderDetail();

    const skeleton = await screen.findByRole("status");
    expect(skeleton).toHaveTextContent("Loading confidence and history…");
    expect(skeleton).toHaveAttribute("data-variant", "list");
    expect(screen.queryByRole("heading", { name: "Last change" })).toBeNull();

    pending.resolve(detail({ versions: [AGENT_WRITER] }));
    await lastChangeLine();
    // One skeleton, and it goes when the data lands: no second spinner for the writer.
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("keeps the existing alert when the detail request fails", async () => {
    mockApi.memoryNode.mockRejectedValue(new ApiError(500, "the request failed", "server error"));
    renderDetail();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load this learning's history");
    // No writer line to show, and no second error state invented for it.
    expect(screen.queryByRole("heading", { name: "Last change" })).toBeNull();
  });
});
