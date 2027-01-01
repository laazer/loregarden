import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { claudeLoginApi, type ClaudeLoginResponse, type ClaudeLoginSession } from "../../api/claudeLoginApi";
import { api, type UsageSnapshot } from "../../api/client";
import { useUsageSnapshot } from "../../hooks/useUsageSnapshot";
import { UsageModal } from "../UsageModal";

jest.mock("../../api/claudeLoginApi", () => ({
  claudeLoginApi: { read: jest.fn(), start: jest.fn(), submitCode: jest.fn(), cancel: jest.fn() },
}));
jest.mock("../../api/client", () => ({ api: { usage: jest.fn() } }));

const loginApi = jest.mocked(claudeLoginApi);
const usageApi = jest.mocked(api.usage);

function usage(needsLogin: boolean, fetchedAt: string): UsageSnapshot {
  return {
    providers: [
      {
        provider: "claude",
        plan: "Max 20x",
        logged_in: true,
        error: needsLogin ? "Claude session expired. Sign in again." : null,
        needs_login: needsLogin,
        meters: [
          {
            key: "seven_day",
            label: "Weekly",
            used: needsLogin ? 10 : 42,
            limit: 100,
            unit: "percent",
            percent_used: needsLogin ? 10 : 42,
            resets_at: null,
            status: "ok",
          },
        ],
        breakdown: [],
        from_cache: needsLogin,
        cached_at: null,
        configured_model: null,
        active_adapter: true,
        observed_at: null,
      },
    ],
    near_limit: false,
    warnings: [],
    fetched_at: fetchedAt,
  };
}

const EXPIRED = usage(true, "2027-01-01T12:00:00+00:00");
const LIVE = usage(false, "2027-01-01T12:10:00+00:00");

function login(session: Partial<ClaudeLoginSession> = {}): ClaudeLoginResponse {
  return {
    status: session.phase === "waiting" ? null : { logged_in: false, auth_method: null, error: null },
    session: {
      phase: "idle",
      manual_url: null,
      error: null,
      started_at: null,
      finished_at: null,
      code_submitted: false,
      ...session,
    },
  };
}

const WAITING = login({ phase: "waiting", manual_url: "https://claude.com/cai/oauth/authorize?code=true" });
const SUCCEEDED = login({ phase: "succeeded", finished_at: "2027-01-01T12:05:00+00:00" });

function Modal() {
  const { query, refresh } = useUsageSnapshot();
  return (
    <UsageModal
      open
      snapshot={query.data}
      isLoading={query.isFetching}
      error={query.error}
      onClose={() => {}}
      onRefresh={refresh}
    />
  );
}

function renderModal() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <Modal />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.resetAllMocks();
  // Only a forced read is live; a plain one is the server's cached snapshot.
  usageApi.mockImplementation(async (force) => (force ? LIVE : EXPIRED));
  loginApi.read.mockResolvedValue(login());
});

afterEach(() => {
  jest.useRealTimers();
});

test("an expired Claude login is signed in from its row, and the live limits replace the button", async () => {
  jest.useFakeTimers();
  const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
  loginApi.start.mockResolvedValue(WAITING);
  renderModal();

  await user.click(await screen.findByRole("button", { name: "Sign in to Claude" }));

  expect(loginApi.start).toHaveBeenCalledTimes(1);
  expect(await screen.findByRole("link", { name: "Open the sign-in page" })).toHaveAttribute(
    "href",
    "https://claude.com/cai/oauth/authorize?code=true",
  );
  expect(usageApi).not.toHaveBeenCalledWith(true);

  loginApi.read.mockResolvedValue(SUCCEEDED);
  await act(async () => {
    await jest.advanceTimersByTimeAsync(2000);
  });

  expect(await screen.findByText("42%")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Sign in to Claude" })).not.toBeInTheDocument();
  expect(screen.queryByText(/session expired/)).not.toBeInTheDocument();
});

test("a login that finished while the modal was closed refreshes the stale reading", async () => {
  loginApi.read.mockResolvedValue(SUCCEEDED);
  renderModal();

  expect(await screen.findByText("42%")).toBeInTheDocument();
  expect(usageApi.mock.calls.filter(([force]) => force)).toHaveLength(1);
});

test("an older login that has since expired offers the sign-in again, without re-reading usage", async () => {
  loginApi.read.mockResolvedValue(login({ phase: "succeeded", finished_at: "2026-12-01T00:00:00+00:00" }));
  renderModal();

  // Disabled until the login's own state has been read.
  await waitFor(() => expect(screen.getByRole("button", { name: "Sign in to Claude" })).toBeEnabled());
  expect(usageApi).not.toHaveBeenCalledWith(true);
});

test("a failed sign-in says why and can be started again", async () => {
  loginApi.read.mockResolvedValue(login({ phase: "failed", error: "Login did not complete (exit 1)." }));
  renderModal();

  expect(await screen.findByRole("alert")).toHaveTextContent("Login did not complete (exit 1).");
  expect(screen.getByRole("button", { name: "Sign in to Claude" })).toBeEnabled();
});

test("a waiting sign-in can be cancelled", async () => {
  const user = userEvent.setup();
  loginApi.read.mockResolvedValue(WAITING);
  loginApi.cancel.mockResolvedValue(login({ phase: "cancelled" }));
  renderModal();

  await user.click(await screen.findByRole("button", { name: "Cancel sign-in" }));

  expect(await screen.findByRole("button", { name: "Sign in to Claude" })).toBeEnabled();
});

test("a login that cannot be read is not shown as a working button", async () => {
  loginApi.read.mockRejectedValue(new Error("boom"));
  renderModal();

  expect(await screen.findByText(/The Claude login didn’t load/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Sign in to Claude" })).not.toBeInTheDocument();
});

test("a working Claude login shows no sign-in and does not ask about one", async () => {
  usageApi.mockResolvedValue(LIVE);
  renderModal();

  expect(await screen.findByText("42%")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Sign in to Claude" })).not.toBeInTheDocument();
  expect(loginApi.read).not.toHaveBeenCalled();
});

test("a rejected token with no plan to name is not titled as signed in", async () => {
  usageApi.mockResolvedValue({ ...EXPIRED, providers: [{ ...EXPIRED.providers[0], plan: null }] });
  renderModal();

  expect(await screen.findByRole("heading", { name: "Not signed in" })).toBeInTheDocument();
});
