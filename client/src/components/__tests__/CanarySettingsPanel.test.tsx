import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { canaryApi, type NightlyCanarySetting } from "../../api/canaryApi";
import { CanarySettingsPanel } from "../CanarySettingsPanel";

jest.mock("../../api/canaryApi", () => ({
  ...jest.requireActual("../../api/canaryApi"),
  canaryApi: { setting: jest.fn(), saveSetting: jest.fn() },
}));

const mockedSetting = canaryApi.setting as jest.Mock;
const mockedSave = canaryApi.saveSetting as jest.Mock;

function setting(over: Partial<NightlyCanarySetting> = {}): NightlyCanarySetting {
  return {
    enabled: false,
    source: "server_default",
    server_default: false,
    sandbox: false,
    utc_hour: 7,
    updated_at: null,
    ...over,
  };
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <CanarySettingsPanel onClose={jest.fn()} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mockedSetting.mockReset();
  mockedSave.mockReset();
});

test("says whether canaries run and where the value comes from", async () => {
  mockedSetting.mockResolvedValue(setting());
  renderPanel();

  expect(screen.getByText("Loading the canary switch…")).toBeInTheDocument();
  const toggle = await screen.findByRole("switch", { name: "Run nightly canaries for every workspace" });
  expect(toggle).not.toBeChecked();
  expect(screen.getByText("Off: no workspace gets a nightly canary.")).toBeInTheDocument();
  expect(screen.getByText(/the server's environment \(LOREGARDEN_NIGHTLY_CANARY_ENABLED\) says off/)).toBeInTheDocument();
});

test("flipping the switch saves it and shows the start hour", async () => {
  const user = userEvent.setup();
  mockedSetting.mockResolvedValue(setting());
  let finish: (value: NightlyCanarySetting) => void = () => {};
  mockedSave.mockImplementation(() => new Promise((resolve) => (finish = resolve)));
  renderPanel();

  const toggle = await screen.findByRole("switch");
  await user.click(toggle);

  expect(mockedSave).toHaveBeenCalledWith(true);
  expect(screen.getByText("Saving…")).toBeInTheDocument();
  expect(toggle).toBeChecked();
  expect(toggle).toHaveFocus();

  finish(setting({ enabled: true, source: "stored", updated_at: "2026-12-19T10:00:00" }));
  expect(await screen.findByText(/^On: each night at 07:00 UTC/)).toBeInTheDocument();
  // An offset-less server time is UTC, rendered with its zone named.
  expect(screen.getByText(/^Set here Dec 19, 2026, .* (UTC|GMT|[A-Z]{3,4})\./)).toBeInTheDocument();
  expect(toggle).toBeChecked();
});

test("a failed save says so and the switch snaps back", async () => {
  const user = userEvent.setup();
  mockedSetting.mockResolvedValue(setting());
  mockedSave.mockRejectedValue(new Error("server said no"));
  renderPanel();

  const toggle = await screen.findByRole("switch");
  await user.click(toggle);

  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Could not save the canary switch, so it is still off");
  expect(alert).toHaveTextContent("server said no");
  await waitFor(() => expect(toggle).not.toBeChecked());
});

test("a failed load is shown with a retry", async () => {
  const user = userEvent.setup();
  mockedSetting.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(setting({ enabled: true }));
  renderPanel();

  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the canary switch: offline");
  await user.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("switch")).toBeChecked();
});

test("a sandbox says it never runs one", async () => {
  mockedSetting.mockResolvedValue(setting({ enabled: true, sandbox: true }));
  renderPanel();

  expect(await screen.findByText("The switch is on, but this is a sandbox server: it never starts a canary.")).toBeInTheDocument();
});
