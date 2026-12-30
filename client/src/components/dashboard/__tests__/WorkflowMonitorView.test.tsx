import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError } from "../../../api/http";
import type { MonitorFinding } from "../../../api/types";
import {
  deferred,
  finding,
  readReason,
  renderView,
} from "./workflowMonitorFixtures";

/**
 * All five states are pinned, because the one that matters most here is the one
 * a panel like this normally gets wrong: an error must not render as an empty
 * list. "The monitor has nothing to report" and "we could not ask the monitor"
 * are opposite facts about the pipeline, and collapsing them into one blank
 * pane is the failure this whole surface exists to stop.
 *
 * Where focus goes across the retry lives in WorkflowMonitorView.focus.test.tsx.
 */

const monitorFindings = jest.fn();

jest.mock("../../../api/client", () => ({
  api: { monitorFindings: (ticketId?: string) => monitorFindings(ticketId) },
}));

beforeEach(() => monitorFindings.mockReset());
beforeEach(() => monitorFindings.mockReset());

it("asks for every finding, with no ticket id", async () => {
  monitorFindings.mockResolvedValue([finding()]);

  renderView();

  await waitFor(() => expect(monitorFindings).toHaveBeenCalled());
  expect(monitorFindings).toHaveBeenCalledWith(undefined);
});

it("groups recurrence across tickets and says how many it spans", async () => {
  monitorFindings.mockResolvedValue([
    finding({ ticket_id: "t1", ticket_external_id: "lor-x-1" }),
    finding({ ticket_id: "t2", ticket_external_id: "lor-x-2" }),
    finding({ ticket_id: "t3", ticket_external_id: "lor-x-3" }),
  ]);

  renderView();

  expect(
    await screen.findByRole("heading", { name: "Recurring across tickets" }),
  ).toBeInTheDocument();
  expect(screen.getByText("3 tickets")).toBeInTheDocument();
});

describe("a finding several tickets share", () => {
  const shared = (id: string, over: Partial<MonitorFinding> = {}) =>
    finding({
      ticket_id: id,
      ticket_external_id: `lor-x-${id}`,
      ticket_title: `Ticket ${id}`,
      condition: "invariant_unrepaired",
      stage_key: "caps",
      summary: "Split the ticket the finding names.",
      evidence: { detail: `lor-x-${id} holds 18 criteria` },
      ...over,
    });

  it("is said once, with each ticket linked and its own detail beside it", async () => {
    monitorFindings.mockResolvedValue([shared("1"), shared("2"), shared("3"), shared("3")]);
    renderView();

    expect(await screen.findAllByText("Split the ticket the finding names.")).toHaveLength(1);
    expect(screen.queryByRole("heading", { name: "By ticket" })).not.toBeInTheDocument();
    for (const id of ["1", "2", "3"]) {
      const row = screen.getByText(new RegExp(`Ticket ${id}`)).closest("li") as HTMLElement;
      expect(within(row).getByRole("link")).toHaveAttribute("href", expect.stringContaining(`/tickets/${id}`));
      expect(row.textContent?.match(new RegExp(`lor-x-${id}`, "g"))).toHaveLength(1);
      expect(row).toHaveTextContent("holds 18 criteria");
      expect(row).not.toHaveTextContent("Split the ticket");
    }
    expect(screen.getByText(/· 2 runs/)).toBeInTheDocument();
  });

  it("counts a ticket's repeats when it has no detail of its own", async () => {
    monitorFindings.mockResolvedValue(["1", "2", "2"].map((id) => shared(id, { evidence: {} })));
    renderView();

    expect((await screen.findByText(/· 2 runs/)).closest("li")).toHaveTextContent("Ticket 2");
  });

  it("shows each ticket's own sentence when they differ", async () => {
    monitorFindings.mockResolvedValue([
      shared("1", { summary: "Dispatched 29 times.", evidence: {} }),
      shared("2", { summary: "Dispatched 4 times.", evidence: {} }),
    ]);
    renderView();

    expect((await screen.findByText(/Ticket 1/)).closest("li")).toHaveTextContent("Dispatched 29 times.");
    expect(screen.getByText(/Ticket 2/).closest("li")).toHaveTextContent("Dispatched 4 times.");
  });

  it("lists the first 25 tickets and the rest on request", async () => {
    monitorFindings.mockResolvedValue(Array.from({ length: 26 }, (_, n) => shared(String(100 + n))));
    renderView();

    await screen.findByText("26 tickets");
    expect(screen.getAllByRole("link", { hidden: true })).toHaveLength(25);
    await userEvent.click(screen.getByText("Show all 26 tickets"));
    expect(screen.getAllByRole("link", { hidden: true })).toHaveLength(26);
    await userEvent.click(screen.getByText("Show first 25"));
    expect(screen.getAllByRole("link", { hidden: true })).toHaveLength(25);
  });

  it("offers no more when 25 is all there is", async () => {
    monitorFindings.mockResolvedValue(Array.from({ length: 25 }, (_, n) => shared(String(100 + n))));
    renderView();

    await screen.findByText("25 tickets");
    expect(screen.getAllByRole("link", { hidden: true })).toHaveLength(25);
    expect(screen.queryByText(/^Show all/)).not.toBeInTheDocument();
  });

  it("is not read as nothing to show when it is all there is", async () => {
    monitorFindings.mockResolvedValue([shared("1"), shared("2"), shared("9", { ticket_state: "done" })]);
    renderView();

    await screen.findByText("2 tickets");
    expect(screen.queryByText("Nothing on live tickets")).not.toBeInTheDocument();
    expect(screen.getByText(/1 more finding is on finished tickets/)).toBeInTheDocument();
  });

  it("narrows with the filter without becoming a one-off, and clears back", async () => {
    monitorFindings.mockResolvedValue([shared("1"), shared("2"), finding({ ticket_id: "8", ticket_title: "Lone" })]);
    renderView();

    const filter = await screen.findByRole("searchbox", { name: /^Filter findings/ });
    await userEvent.type(filter, "lor-x-2");
    expect(screen.getByText("1 of 2 tickets")).toBeInTheDocument();
    expect(screen.getByText(/Ticket 2/).closest("details")).toHaveAttribute("open");
    expect(screen.queryByText(/Ticket 1/)).not.toBeInTheDocument();
    expect(screen.queryByText("Lone")).not.toBeInTheDocument();

    await userEvent.type(filter, "zzz");
    expect(screen.getByText("No findings match “lor-x-2zzz”")).toBeInTheDocument();
    expect(screen.queryByText("Nothing on live tickets")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Clear filter" }));
    expect(screen.getByText("2 tickets").closest("details")).not.toHaveAttribute("open");
    expect(screen.getByText("Lone")).toBeInTheDocument();
    expect(filter).toHaveFocus();
  });
});

it("shows a lone finding's own detail with its summary", async () => {
  monitorFindings.mockResolvedValue([finding({ evidence: { detail: "lor-x-1 holds 18 criteria" } })]);

  renderView();

  expect((await screen.findByText(/attempted 12x/)).closest("li")).toHaveTextContent("holds 18 criteria");
});

it("names each ticket and links to it", async () => {
  monitorFindings.mockResolvedValue([finding({ ticket_id: "t1" })]);

  renderView();

  const link = await screen.findByRole("link", {
    name: /lor-x-1.*Fix the flaky review/,
  });
  expect(link).toHaveAttribute("href", expect.stringContaining("/tickets/t1"));
});

it("folds the same condition from several runs of one ticket into one line", async () => {
  monitorFindings.mockResolvedValue([finding(), finding(), finding()]);

  renderView();

  expect(await screen.findByText(/· 3 runs/)).toBeInTheDocument();
  expect(screen.getAllByText(/attempted 12x/)).toHaveLength(1);
});

it("hides findings on finished tickets until asked for everything", async () => {
  monitorFindings.mockResolvedValue([
    finding({ ticket_id: "live", ticket_external_id: "lor-live-1" }),
    finding({
      ticket_id: "old",
      ticket_external_id: "lor-old-2",
      ticket_state: "done",
    }),
  ]);

  renderView();

  expect(await screen.findByText("lor-live-1")).toBeInTheDocument();
  expect(screen.queryByText("lor-old-2")).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: /everything/i }));

  expect(screen.getAllByText("lor-old-2").length).toBeGreaterThan(0);
});

it("says so when every finding is on a finished ticket, rather than looking empty", async () => {
  monitorFindings.mockResolvedValue([finding({ ticket_state: "done" })]);

  renderView();

  expect(
    await screen.findByText("Nothing on live tickets"),
  ).toBeInTheDocument();
});

it("puts the selected ticket's own findings first", async () => {
  monitorFindings.mockResolvedValue([
    finding({ ticket_id: "other", ticket_external_id: "lor-other-9" }),
    finding({ ticket_id: "mine", ticket_external_id: "lor-mine-4" }),
  ]);

  renderView("mine");

  const section = await screen.findByRole("heading", {
    name: "On this ticket",
  });
  expect(section.parentElement).toHaveTextContent("lor-mine-4");
  expect(section.parentElement).not.toHaveTextContent("lor-other-9");
});

it("never renders the occurrences count, which counts sweep ticks", async () => {
  // The live endpoint returns 5989 for every finding: two days of the reconcile
  // sweep re-observing the same condition. Rendering it reads as 5989 thrashes.
  monitorFindings.mockResolvedValue([
    finding({ occurrences: 5989, first_seen: "2026-09-09T00:33:19Z" }),
  ]);

  renderView();

  await screen.findByText("Stage thrash");
  expect(screen.queryByText(/5989/)).not.toBeInTheDocument();
});

it("names the stage alongside the condition", async () => {
  monitorFindings.mockResolvedValue([finding()]);

  renderView();

  expect(await screen.findByText("script_review")).toBeInTheDocument();
  expect(screen.getByText(/attempted 12x/)).toBeInTheDocument();
});

it("shows a loading state rather than an empty pane while fetching", async () => {
  monitorFindings.mockReturnValue(new Promise(() => {}));

  renderView();

  expect(screen.getByText(/loading findings/i)).toBeInTheDocument();
  expect(screen.queryByText(/nothing to report/i)).not.toBeInTheDocument();
});

it("distinguishes a failure to ask from having nothing to report", async () => {
  monitorFindings.mockRejectedValue(new Error("monitor endpoint is down"));

  renderView();

  expect(
    await screen.findByText("The monitor’s findings didn’t load"),
  ).toBeInTheDocument();
  expect(await readReason()).toBe("monitor endpoint is down");
  expect(screen.queryByText("Nothing to report")).not.toBeInTheDocument();
});

it("offers a retry that re-asks", async () => {
  monitorFindings
    .mockRejectedValueOnce(new Error("transient"))
    .mockResolvedValue([finding()]);

  renderView();

  const retry = await screen.findByRole("button", { name: "Try again" });
  await userEvent.click(retry);

  expect(await screen.findByText("Stage thrash")).toBeInTheDocument();
});

it("says what would be here when there is genuinely nothing", async () => {
  monitorFindings.mockResolvedValue([]);

  renderView();

  expect(await screen.findByText(/nothing to report/i)).toBeInTheDocument();
});

it("gives the refresh control a name a screen reader can read", async () => {
  monitorFindings.mockResolvedValue([finding()]);

  renderView();

  expect(
    await screen.findByRole("button", { name: /refresh monitor findings/i }),
  ).toBeInTheDocument();
});

it("offers no resolve or dismiss control, because the monitor only reports", async () => {
  monitorFindings.mockResolvedValue([finding()]);

  renderView();

  await screen.findByText("Stage thrash");
  expect(
    screen.queryByRole("button", { name: /resolve|dismiss|fix/i }),
  ).not.toBeInTheDocument();
});

/**
 * lg-milestone-that-1435 — the error pane must survive its own retry.
 *
 * query-core puts a failed-with-no-data query back to `status: "pending"` and
 * clears `error` on `refetch()` (5.101.2 `query.ts:719-728`), so a branch
 * guarded on `isError` and placed *after* the `isPending` branch unmounts the
 * moment the operator presses its own Retry: they are dropped onto "Loading
 * findings…" and lose the reason they were retrying, and the in-flight label
 * and the double-click guard inside the branch can never be reached.
 *
 * Every test below therefore starts from a FIRST-LOAD failure
 * (`mockRejectedValueOnce` with no prior resolve), which is the only broken
 * regime. After one successful load query-core keeps `error` and `isError`
 * because `data` is defined, so a failed 30s poll already renders "Trying…"
 * — that regime is lg-milestone-that-1454's and no test here may assert the
 * label is unreachable.
 */
describe("the error pane across its own retry", () => {
  const stuck = () => new Promise<MonitorFinding[]>(() => {});

  it("keeps the title and the reason on screen while the retry is in flight", async () => {
    // AC4. The retry never settles, so what is asserted is exactly the state
    // the operator was dropped out of before this fix.
    monitorFindings
      .mockRejectedValueOnce(new Error("monitor endpoint is down"))
      .mockImplementation(stuck);

    renderView();

    await userEvent.click(
      await screen.findByRole("button", { name: "Try again" }),
    );

    expect(
      screen.getByText("The monitor’s findings didn’t load"),
    ).toBeInTheDocument();
    expect(await readReason()).toBe("monitor endpoint is down");
    expect(screen.queryByText(/loading findings/i)).not.toBeInTheDocument();
    expect(screen.queryByText("Nothing to report")).not.toBeInTheDocument();
  });

  it("marks the retry busy while it is in flight, says so, and swallows a second click", async () => {
    // AC5. The guard the old branch claimed and did not have: with the branch
    // unmounting on click, `disabled={findings.isFetching}` was never evaluated
    // against a fetching query.
    const second = deferred<MonitorFinding[]>();
    monitorFindings
      .mockRejectedValueOnce(new Error("monitor endpoint is down"))
      .mockReturnValueOnce(second.promise)
      .mockResolvedValue([finding()]);

    renderView();
    const retry = await screen.findByRole("button", { name: "Try again" });
    await userEvent.click(retry);

    expect(retry).toHaveAttribute("aria-disabled", "true");
    expect(retry).toHaveTextContent("Trying…");
    expect(monitorFindings).toHaveBeenCalledTimes(2);

    await userEvent.click(retry);
    expect(monitorFindings).toHaveBeenCalledTimes(2);

    second.resolve([finding()]);

    expect(await screen.findByText("Stage thrash")).toBeInTheDocument();
    expect(
      screen.queryByText("The monitor’s findings didn’t load"),
    ).not.toBeInTheDocument();
  });

  it("offers the retry and the recorded error, and nothing else", async () => {
    monitorFindings.mockRejectedValue(new Error("monitor endpoint is down"));

    renderView();

    const alert = await screen.findByRole("alert");
    const controls = screen.getAllByRole("button");
    expect(controls.map((control) => control.textContent)).toEqual(["Try again", "See the error"]);
    for (const control of controls) expect(alert).toContainElement(control);
  });

  it("announces itself, because a later retry can fail for a different reason", async () => {
    // AC9. The pane now persists, so the reason changing under the operator is
    // a live possibility rather than a remount.
    const second = deferred<MonitorFinding[]>();
    monitorFindings
      .mockRejectedValueOnce(new Error("monitor endpoint is down"))
      .mockReturnValueOnce(second.promise);

    renderView();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The monitor’s findings didn’t load");

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    second.reject(new Error("the gateway refused the connection"));

    await screen.findByRole("button", { name: "Try again" });
    expect(await readReason()).toBe("the gateway refused the connection");
    expect(screen.getByRole("alert")).toBe(alert);
  });

  it("adds no spinner or progress indicator while retrying, and keeps the reason readable", async () => {
    // AC11. The disabled attribute and the label change are the whole
    // affordance; the reason must not be replaced or hidden by the wait.
    monitorFindings
      .mockRejectedValueOnce(new Error("monitor endpoint is down"))
      .mockImplementation(stuck);

    renderView();
    await userEvent.click(
      await screen.findByRole("button", { name: "Try again" }),
    );

    expect(await readReason()).toBe("monitor endpoint is down");
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("keeps the failure when the selected ticket changes, because the read is workspace-wide", async () => {
    // AC6, and this is the INVERSE of the test the original AC3 prescribed.
    // api.monitorFindings() takes no argument and the key is constant, so
    // selecting another ticket re-reads nothing and the failure is still true.
    // Keying the hold to ticketId would drop it here while the query stayed in
    // `error` with no data — and execution would fall through to the
    // `!all.length` branch, so the monitor would report "Nothing to report":
    // health it never asked about, the single failure this surface exists to
    // stop.
    monitorFindings.mockRejectedValue(new Error("monitor endpoint is down"));

    const { setTicket } = renderView("ticket-a");
    await screen.findByText("The monitor’s findings didn’t load");

    setTicket("ticket-b");

    expect(
      screen.getByText("The monitor’s findings didn’t load"),
    ).toBeInTheDocument();
    expect(await readReason()).toBe("monitor endpoint is down");
    expect(screen.queryByText("Nothing to report")).not.toBeInTheDocument();
    expect(screen.queryByText(/loading findings/i)).not.toBeInTheDocument();
    expect(monitorFindings).toHaveBeenCalledTimes(1);
  });

  it("keeps a proxy error page off the pane, whole behind See the error", async () => {
    // `request()` falls back to `message = text` when the body is not JSON, so
    // a gateway's HTML page arrives here verbatim.
    const page = `<!doctype html><html><body><h1>502 Bad Gateway</h1>${"<p>upstream connect error</p>".repeat(140)}</body></html>`;
    monitorFindings.mockRejectedValue(new Error(page));

    renderView();

    expect(await screen.findByRole("alert")).not.toHaveTextContent("upstream connect error");
    expect(await readReason()).toBe(page);
  });
});


/**
 * lg-milestone-that-1435, test-break — the same criteria, approached from the
 * states and mutations the designed oracles leave open.
 *
 * Every test here still starts from a FIRST-LOAD failure, for the reason AC12
 * gives: after one successful load query-core keeps `error`, so the
 * data-present regime is lg-milestone-that-1454's and nothing here may pin it.
 */
describe("the error pane, adversarially", () => {
  const stuck = () => new Promise<MonitorFinding[]>(() => {});

  it("never shows a bare reason when the failure carries no message", async () => {
    // Real and routine: HTTP/2 has no reason phrase, so `res.statusText` is the
    // empty string, and a 502 with an empty body reaches `request()` as
    // `new ApiError(502, "")`. describeError recovers the status line, and
    // without it the pane would render a period with nothing in front of it.
    monitorFindings.mockRejectedValue(new ApiError(502, "", undefined));

    renderView();

    await screen.findByText("The monitor’s findings didn’t load");
    expect(await readReason()).toBe("Request failed (502)");
  });

  it("says the request gave no reason when the rejection is not an error at all", async () => {
    monitorFindings.mockRejectedValue({ status: 502 });

    renderView();

    await screen.findByRole("alert");
    expect(await readReason()).toBe("The request failed without saying why.");
  });

  it("announces once, with one alert on screen", async () => {
    monitorFindings.mockRejectedValue(new Error("monitor endpoint is down"));
    renderView();
    expect(await screen.findAllByRole("alert")).toHaveLength(1);
  });

  it("drops a click that lands while a retry is in flight", async () => {
    // fireEvent dispatches whatever the attributes say, so this is the handler's own guard.
    monitorFindings
      .mockRejectedValueOnce(new Error("monitor endpoint is down"))
      .mockImplementation(stuck);

    renderView();
    const retry = await screen.findByRole("button", { name: "Try again" });
    await userEvent.click(retry);
    expect(monitorFindings).toHaveBeenCalledTimes(2);

    fireEvent.click(retry);
    fireEvent.click(retry);

    expect(monitorFindings).toHaveBeenCalledTimes(2);
    expect(retry).toHaveAttribute("aria-disabled", "true");
  });

  it("keeps the failure across a ticket switch and still retries afterwards", async () => {
    // AC4 and AC6 together, which is the order the operator actually produces:
    // the first read fails, they click another ticket while reading the reason,
    // and only then press Retry. A hold keyed to ticketId is already gone by
    // the time the click lands, so the click would be made against a pane that
    // had fallen through to "Nothing to report".
    monitorFindings
      .mockRejectedValueOnce(new Error("monitor endpoint is down"))
      .mockResolvedValue([finding()]);

    const { setTicket } = renderView("ticket-a");
    await screen.findByText("The monitor’s findings didn’t load");

    setTicket("ticket-b");
    expect(screen.getByRole("alert")).toHaveTextContent("The monitor’s findings didn’t load");

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByText("Stage thrash")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("returns focus on every retry that settles, not only the first", async () => {
    // The effect is keyed on a true → false transition, and a latch that only
    // fires once satisfies AC10's single-retry oracle. An operator retrying a
    // down endpoint presses it repeatedly; the second press must not strand
    // them on <body> for the rest of the outage.
    const second = deferred<MonitorFinding[]>();
    const third = deferred<MonitorFinding[]>();
    monitorFindings
      .mockRejectedValueOnce(new Error("monitor endpoint is down"))
      .mockReturnValueOnce(second.promise)
      .mockReturnValueOnce(third.promise);

    renderView();
    await userEvent.click(
      await screen.findByRole("button", { name: "Try again" }),
    );
    second.reject(new Error("monitor endpoint is down"));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Try again" })).toHaveAttribute("aria-disabled", "false"),
    );
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Try again" }),
    );

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    third.reject(new Error("the gateway refused the connection"));

    await screen.findByRole("button", { name: "Try again" });
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Try again" }),
    );
    expect(await readReason()).toBe("the gateway refused the connection");
  });
});

it("announces a poll that fails in a different way, in the same alert", async () => {
  // Two reads, no click: a changed kind of failure is a change of fact, and
  // what the operator does next depends on it.
  const poll = deferred<MonitorFinding[]>();
  monitorFindings
    .mockRejectedValueOnce(new ApiError(503, "gateway"))
    .mockReturnValueOnce(poll.promise);

  const { startPoll } = renderView();
  const alert = await screen.findByRole("alert");
  const before = alert.textContent;

  const started = startPoll();
  await act(async () => {
    poll.reject(new ApiError(403, "forbidden"));
    await started;
  });

  await waitFor(() => expect(alert.textContent).not.toBe(before));
  expect(screen.getByRole("alert")).toBe(alert);
  expect(await readReason()).toBe("forbidden");
});
