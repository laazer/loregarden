/** The topbar says when the server is about to restart, and whether that pauses tickets. */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { versionApi, type ServerUpdate } from "../../api/versionApi";
import { formatClockTime } from "../../lib/timestamps";
import { ServerUpdateIndicator } from "../ServerUpdateIndicator";

jest.mock("../../api/versionApi", () => ({ versionApi: { update: jest.fn() } }));
const update = versionApi.update as jest.MockedFunction<typeof versionApi.update>;

const NOTHING: ServerUpdate = {
  phase: "none",
  waiting_since: "",
  pauses_at: "",
  restarts_by: "",
  waiting_on: [],
  error: "",
};
const WAITING: ServerUpdate = {
  ...NOTHING,
  phase: "waiting",
  waiting_since: "2026-12-24T00:16:06Z",
  pauses_at: "2026-12-24T02:16:06Z",
  waiting_on: [{ ticket_id: "t-491", external_id: "lg-milestone-that-491", doing: "publishing" }],
};
const PAUSED: ServerUpdate = { ...WAITING, phase: "paused", pauses_at: "", restarts_by: "2026-12-24T02:26:06Z" };

function renderIndicator() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ServerUpdateIndicator />
        <button type="button">elsewhere</button>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

async function openPopup(name: RegExp) {
  await userEvent.click(await screen.findByRole("button", { name }));
  return screen.getByRole("dialog");
}

beforeEach(() => update.mockReset());

test("nothing is shown while no update is on its way", async () => {
  update.mockResolvedValue(NOTHING);
  renderIndicator();
  await act(async () => {});
  expect(update).toHaveBeenCalled();
  expect(screen.getAllByRole("button")).toHaveLength(1);
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
});

test("while an update only waits, it says nothing is paused and when that would change", async () => {
  update.mockResolvedValue(WAITING);
  renderIndicator();
  const popup = await openPopup(/^Update waiting/);
  expect(popup).toHaveTextContent("Nothing is paused");
  expect(popup).toHaveTextContent(`about ${formatClockTime(WAITING.pauses_at)}, if it is still waiting`);
  expect(popup).not.toHaveTextContent("Restarts");
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
});

test("while work is held, it says so, by when it ends, and links what it waits for", async () => {
  update.mockResolvedValue(PAUSED);
  renderIndicator();
  const popup = await openPopup(/^New work paused/);
  expect(popup).toHaveAccessibleName("New work is paused for an update");
  expect(popup).toHaveTextContent(`by about ${formatClockTime(PAUSED.restarts_by)}, even if work is still running`);
  expect(within(popup).getByRole("link", { name: "lg-milestone-that-491" })).toHaveAttribute(
    "href",
    "/tickets/t-491/timeline",
  );
  expect(popup).toHaveTextContent("publishing");
  expect(screen.getByRole("status")).toHaveTextContent("New work is paused for an update");
});

test("a long list is cut to five and a count, and a chat turn is not a link", async () => {
  const tickets = Array.from({ length: 7 }, (_, n) => ({
    ticket_id: `t-${n}`,
    external_id: `lg-x-${n}`,
    doing: "at verify",
  }));
  update.mockResolvedValue({
    ...PAUSED,
    waiting_on: [{ ticket_id: "", external_id: "", doing: "a chat turn" }, ...tickets],
  });
  renderIndicator();
  const popup = await openPopup(/^New work paused/);
  expect(within(popup).getAllByRole("link")).toHaveLength(4);
  expect(popup).toHaveTextContent("a chat turn");
  expect(popup).toHaveTextContent("and 3 more");
});

test("a restart in progress names no deadline and no blockers", async () => {
  update.mockResolvedValue({ ...PAUSED, phase: "restarting" });
  renderIndicator();
  const popup = await openPopup(/^Restarting/);
  expect(popup).toHaveTextContent("usually back in about a minute");
  expect(within(popup).queryByRole("link")).not.toBeInTheDocument();
  expect(popup).not.toHaveTextContent("Restarts");
});

test("Escape closes the popup and returns focus to the button", async () => {
  update.mockResolvedValue(PAUSED);
  renderIndicator();
  const popup = await openPopup(/^New work paused/);
  await userEvent.tab();
  expect(within(popup).getByRole("link")).toHaveFocus();
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^New work paused/ })).toHaveFocus();
});

test("a click elsewhere closes the popup", async () => {
  update.mockResolvedValue(PAUSED);
  renderIndicator();
  await openPopup(/^New work paused/);
  await userEvent.click(screen.getByRole("button", { name: "elsewhere" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("a server that stops answering keeps the last status and says it may be old", async () => {
  update.mockResolvedValueOnce(PAUSED).mockRejectedValue(new Error("down"));
  const client = renderIndicator();
  await openPopup(/^New work paused/);
  await act(async () => {
    await client.refetchQueries({ queryKey: ["server-update"] });
  });
  expect(await screen.findByText(/may be out of date/)).toBeInTheDocument();
});

test("it goes away when the update is over, and the next one does not open its popup", async () => {
  update.mockResolvedValueOnce(PAUSED).mockResolvedValueOnce(NOTHING).mockResolvedValue(WAITING);
  const client = renderIndicator();
  await openPopup(/^New work paused/);
  await act(async () => {
    await client.refetchQueries({ queryKey: ["server-update"] });
  });
  await waitFor(() => expect(screen.queryByRole("button", { name: /paused/ })).not.toBeInTheDocument());
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  await act(async () => {
    await client.refetchQueries({ queryKey: ["server-update"] });
  });
  expect(await screen.findByRole("button", { name: /^Update waiting/ })).toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("a pause whose reason could not be read says why", async () => {
  update.mockResolvedValue({ ...NOTHING, phase: "paused", error: "follow-main.json is not JSON" });
  renderIndicator();
  expect(await openPopup(/^New work paused/)).toHaveTextContent("could not be read: follow-main.json is not JSON");
});
