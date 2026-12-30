import { QueryClient } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { ApiError } from "../../../api/http";
import {
  workspaceDashboardApi,
  workspaceDashboardKeys,
  type WorkspacePreviewStatus,
} from "../../../api/workspaceDashboardApi";
import { copyText } from "../../../lib/clipboard";
import { platform } from "../../../services/platform";
import { useToastStore } from "../../../state/toastStore";
import { renderWithRouter } from "../../../test/renderWithRouter";
import { WebEmbedFrame } from "../../views/primitives/WebEmbedFrame";
import { PreviewSection } from "../PreviewSection";

jest.mock("../../../api/workspaceDashboardApi", () => ({
  ...jest.requireActual("../../../api/workspaceDashboardApi"),
  workspaceDashboardApi: {
    remote: jest.fn(),
    pullRequests: jest.fn(),
    activity: jest.fn(),
    preview: jest.fn(),
  },
}));

jest.mock("../../../lib/clipboard", () => ({
  copyText: jest.fn(),
}));

const mockApi = workspaceDashboardApi as jest.Mocked<typeof workspaceDashboardApi>;
const mockCopyText = copyText as jest.MockedFunction<typeof copyText>;

const CONFIG_PATH = ".loregarden/preview.yaml";

function status(overrides: Partial<WorkspacePreviewStatus>): WorkspacePreviewStatus {
  return {
    state: "unconfigured",
    url: null,
    config_path: CONFIG_PATH,
    error: null,
    ...overrides,
  };
}

function renderSection(slug = "loregarden") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return {
    client,
    ...renderWithRouter(<PreviewSection workspaceSlug={slug} />, { queryClient: client }),
  };
}

/**
 * The state label in the heading's count slot (D5). Scoped to the heading
 * because the frame's own loading skeleton (D6) is a second role="status".
 */
function stateLabel() {
  return within(screen.getByRole("heading", { name: /Preview/ })).getByRole("status");
}

async function pollPreview(client: QueryClient, slug = "loregarden") {
  await act(async () => {
    await client.refetchQueries({ queryKey: workspaceDashboardKeys.preview(slug) });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

beforeEach(() => {
  jest.resetAllMocks();
  useToastStore.setState({ toasts: [] });
});

describe("R6 — WebEmbedFrame default sandbox", () => {
  it("renders sandbox='allow-scripts' when sandbox prop is omitted", () => {
    const { container } = renderWithRouter(<WebEmbedFrame src="https://example.com/" />);
    const iframe = container.querySelector("iframe");
    expect(iframe).not.toBeNull();
    expect(iframe?.getAttribute("sandbox")).toBe("allow-scripts");
  });
});

describe("R1 — Reachable preview renders in a frame", () => {
  it("renders one iframe with exact sandbox tokens, src, and Running status label", async () => {
    mockApi.preview.mockResolvedValue(
      status({ state: "reachable", url: "http://localhost:5174/" }),
    );
    const { container } = renderSection();

    const iframe = await waitFor(() => {
      const el = container.querySelector("iframe");
      expect(el).not.toBeNull();
      return el as HTMLIFrameElement;
    });

    expect(container.querySelectorAll("iframe")).toHaveLength(1);
    expect(iframe.getAttribute("src")).toBe("http://localhost:5174/");
    const tokens = (iframe.getAttribute("sandbox") ?? "").trim().split(/\s+/).sort();
    expect(tokens).toEqual(["allow-forms", "allow-same-origin", "allow-scripts"]);
    expect(stateLabel()).toHaveTextContent("Running");
    expect(screen.getByRole("heading", { name: /Preview/ })).toBeInTheDocument();
  });

  it("Reload preview remounts the iframe and keeps focus on the button (D10, D13, D14)", async () => {
    mockApi.preview.mockResolvedValue(
      status({ state: "reachable", url: "http://localhost:5174/" }),
    );
    const { container } = renderSection();

    const firstIframe = await waitFor(() => {
      const el = container.querySelector("iframe");
      expect(el).not.toBeNull();
      return el as HTMLIFrameElement;
    });

    const reloadBtn = screen.getByRole("button", { name: "Reload preview" });
    reloadBtn.focus();
    fireEvent.click(reloadBtn);

    const secondIframe = container.querySelector("iframe");
    expect(secondIframe).not.toBeNull();
    expect(secondIframe).not.toBe(firstIframe);
    expect(document.activeElement).toBe(reloadBtn);
  });

  it("refuses isAppItself with wording, code URL, Open outside, and no iframe (R1, D10)", async () => {
    // jsdom defaults window.location to http://localhost/ (port "").
    // Use the matching loopback alias 127.0.0.1 on the same protocol+port.
    const selfAlias = `${window.location.protocol}//127.0.0.1${window.location.port ? `:${window.location.port}` : ""}/`;
    mockApi.preview.mockResolvedValue(status({ state: "reachable", url: selfAlias }));
    const openSpy = jest.spyOn(platform, "openExternal").mockResolvedValue();

    const { container } = renderSection();

    expect(
      await screen.findByText(
        /This is Loregarden itself, which cannot run inside its own sandboxed embed\./,
      ),
    ).toBeInTheDocument();
    expect(container.querySelector("iframe")).toBeNull();
    const code = container.querySelector("code");
    expect(code?.textContent).toContain("127.0.0.1");

    const openBtn = screen.getByRole("button", { name: "Open outside" });
    fireEvent.click(openBtn);
    expect(openSpy).toHaveBeenCalledWith(selfAlias);
    openSpy.mockRestore();
  });

  it("renders D9 alert copy when safeEmbedUrl refuses a reachable URL (R1, D10)", async () => {
    mockApi.preview.mockResolvedValue(
      status({ state: "reachable", url: "ftp://localhost:5174/" }),
    );
    const { container } = renderSection();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "This URL cannot be embedded — https is allowed from any host, http only from localhost.",
    );
    expect(container.querySelector("iframe")).toBeNull();
  });
});

describe("R2 — Empty states: Not set up and Not running", () => {
  it("unconfigured shows snippet, Copy button, Not set up label, no iframe, no alert (D7)", async () => {
    mockApi.preview.mockResolvedValue(status({ state: "unconfigured" }));
    mockCopyText.mockResolvedValue(undefined);

    const { container } = renderSection("my-app");

    expect(await screen.findByText(/No preview is set up for my-app\./)).toBeInTheDocument();
    expect(stateLabel()).toHaveTextContent("Not set up");
    expect(container.querySelector("iframe")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();

    const preCode = container.querySelector("pre code");
    expect(preCode?.textContent).toBe("url: http://localhost:5173");

    const copyBtn = screen.getByRole("button", { name: "Copy preview.yaml snippet" });
    await act(async () => {
      fireEvent.click(copyBtn);
    });
    expect(mockCopyText).toHaveBeenCalledWith("url: http://localhost:5173");
    expect(copyBtn).toHaveTextContent("Copied");
  });

  it("Copy failure pushes a toast instead of swallowing the error (D7)", async () => {
    mockApi.preview.mockResolvedValue(status({ state: "unconfigured" }));
    mockCopyText.mockRejectedValue(new Error("clipboard denied"));

    renderSection();
    const copyBtn = await screen.findByRole("button", { name: "Copy preview.yaml snippet" });
    await act(async () => {
      fireEvent.click(copyBtn);
    });

    await waitFor(() => {
      const toasts = useToastStore.getState().toasts;
      expect(toasts.length).toBeGreaterThan(0);
    });
  });

  it("unreachable shows Not running copy, Check again, and prevents double-click while in flight (D8, D13)", async () => {
    mockApi.preview.mockResolvedValueOnce(
      status({ state: "unreachable", url: "http://localhost:5174" }),
    );
    let resolveSecond: (val: WorkspacePreviewStatus) => void = () => {};
    mockApi.preview.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSecond = resolve;
      }),
    );

    const { container } = renderSection();

    expect(
      await screen.findByText(/Nothing is answering at http:\/\/localhost:5174\./),
    ).toBeInTheDocument();
    expect(stateLabel()).toHaveTextContent("Not running");
    expect(container.querySelector("iframe")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();

    const checkBtn = screen.getByRole("button", { name: "Check again" });
    fireEvent.click(checkBtn);

    await waitFor(() => {
      expect(checkBtn).toBeDisabled();
      expect(checkBtn).toHaveAttribute("aria-busy", "true");
      expect(checkBtn).toHaveTextContent("Checking…");
    });

    // Second click while in flight must not trigger another fetch.
    fireEvent.click(checkBtn);
    expect(mockApi.preview).toHaveBeenCalledTimes(2);

    await act(async () => {
      resolveSecond(status({ state: "unreachable", url: "http://localhost:5174" }));
    });
    await waitFor(() => {
      expect(checkBtn).not.toBeDisabled();
      expect(checkBtn).toHaveTextContent("Check again");
    });
  });
});

describe("R4 — Loading, Config error, Fetch failure, Mid-session drop, Polling, Focus", () => {
  it("D6 — draws Loading preview… skeleton while initial read is pending", () => {
    mockApi.preview.mockReturnValue(new Promise(() => {}));
    renderSection();
    expect(screen.getByText("Loading preview…")).toBeInTheDocument();
    expect(within(screen.getByRole("heading", { name: /Preview/ })).queryByRole("status")).toBeNull();
  });

  it("D9 — invalid config renders role=alert with config_path, error, and Check again", async () => {
    mockApi.preview.mockResolvedValue(
      status({ state: "invalid", error: "extra inputs are not permitted" }),
    );
    const { container } = renderSection();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      `${CONFIG_PATH} cannot be used: extra inputs are not permitted`,
    );
    expect(alert).toHaveTextContent(
      "Fix the file and choose Check again; it is also re-read every 5 seconds.",
    );
    expect(within(alert).getByRole("button", { name: "Check again" })).toBeInTheDocument();
    expect(stateLabel()).toHaveTextContent("Config error");
    expect(container.querySelector("iframe")).toBeNull();
  });

  it("D9 — initial fetch failure renders DashboardSection error + Retry", async () => {
    mockApi.preview.mockRejectedValueOnce(new ApiError(500, "boom"));
    mockApi.preview.mockResolvedValueOnce(status({ state: "unconfigured" }));

    renderSection();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The preview status didn’t load");
    fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/No preview is set up/)).toBeInTheDocument();
  });

  it("D9 — fetch failure after frame mounted keeps iframe and shows StaleReadNotice", async () => {
    mockApi.preview.mockResolvedValueOnce(
      status({ state: "reachable", url: "http://localhost:5174/" }),
    );
    const { client, container } = renderSection();

    const iframe = await waitFor(() => {
      const el = container.querySelector("iframe");
      expect(el).not.toBeNull();
      return el as HTMLIFrameElement;
    });

    mockApi.preview.mockRejectedValue(new ApiError(502, "backend restarted"));
    await pollPreview(client);

    expect(container.querySelector("iframe")).toBe(iframe);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText(/backend restarted/)).toBeInTheDocument();
  });

  it("D11 — mid-session drop keeps the exact same iframe across reachable -> unreachable -> reachable, and remounts on url change", async () => {
    mockApi.preview.mockResolvedValueOnce(
      status({ state: "reachable", url: "http://localhost:5174/" }),
    );
    const { client, container } = renderSection();

    const firstIframe = await waitFor(() => {
      const el = container.querySelector("iframe");
      expect(el).not.toBeNull();
      return el as HTMLIFrameElement;
    });

    // Drop to unreachable: iframe MUST stay mounted (same DOM node) with note above it.
    mockApi.preview.mockResolvedValueOnce(
      status({ state: "unreachable", url: "http://localhost:5174/" }),
    );
    await pollPreview(client);

    expect(container.querySelector("iframe")).toBe(firstIframe);
    expect(
      screen.getByText(
        /Nothing is answering at http:\/\/localhost:5174\/ right now\. The frame keeps the last page it loaded\./,
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check again" })).toBeInTheDocument();
    expect(stateLabel()).toHaveTextContent("Not running");

    // Return to reachable with same URL: note disappears, iframe still NOT remounted.
    mockApi.preview.mockResolvedValueOnce(
      status({ state: "reachable", url: "http://localhost:5174/" }),
    );
    await pollPreview(client);

    expect(container.querySelector("iframe")).toBe(firstIframe);
    expect(
      screen.queryByText(/The frame keeps the last page it loaded\./),
    ).toBeNull();
    expect(stateLabel()).toHaveTextContent("Running");

    // Changed URL MUST remount a new iframe.
    mockApi.preview.mockResolvedValueOnce(
      status({ state: "reachable", url: "http://localhost:5175/" }),
    );
    await pollPreview(client);

    const newIframe = container.querySelector("iframe");
    expect(newIframe).not.toBeNull();
    expect(newIframe).not.toBe(firstIframe);
    expect(newIframe?.getAttribute("src")).toBe("http://localhost:5175/");
  });

  it("D12 — polls every 5 s when non-reachable and every 30 s when reachable", async () => {
    jest.useFakeTimers();
    try {
      mockApi.preview.mockResolvedValue(
        status({ state: "unreachable", url: "http://localhost:5174/" }),
      );
      renderSection();

      await waitFor(() => expect(mockApi.preview).toHaveBeenCalledTimes(1));

      await act(async () => {
        jest.advanceTimersByTime(5000);
      });
      await waitFor(() => expect(mockApi.preview).toHaveBeenCalledTimes(2));

      // Switch to reachable: next poll should NOT fire after 5 s, only after 30 s.
      mockApi.preview.mockResolvedValue(
        status({ state: "reachable", url: "http://localhost:5174/" }),
      );
      await act(async () => {
        jest.advanceTimersByTime(5000);
      });
      await waitFor(() => expect(mockApi.preview).toHaveBeenCalledTimes(3));

      await act(async () => {
        jest.advanceTimersByTime(10000);
      });
      expect(mockApi.preview).toHaveBeenCalledTimes(3);

      await act(async () => {
        jest.advanceTimersByTime(20000);
      });
      await waitFor(() => expect(mockApi.preview).toHaveBeenCalledTimes(4));
    } finally {
      jest.useRealTimers();
    }
  });

  it("D14 — poll-driven transition does not steal focus; Check again unmounting itself focuses section h2", async () => {
    mockApi.preview.mockResolvedValueOnce(
      status({ state: "unreachable", url: "http://localhost:5174/" }),
    );
    const { client } = renderSection();

    const checkBtn = await screen.findByRole("button", { name: "Check again" });

    // Focus an unrelated element; a poll transition must not move focus.
    const external = document.createElement("button");
    external.textContent = "Other";
    document.body.appendChild(external);
    external.focus();

    mockApi.preview.mockResolvedValueOnce(
      status({ state: "unreachable", url: "http://localhost:5174/" }),
    );
    await pollPreview(client);
    expect(document.activeElement).toBe(external);
    external.remove();

    // Now focus Check again and click it to transition unreachable -> reachable.
    mockApi.preview.mockResolvedValueOnce(
      status({ state: "reachable", url: "http://localhost:5174/" }),
    );
    checkBtn.focus();
    fireEvent.click(checkBtn);

    const heading = await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
      return screen.getByRole("heading", { name: /Preview/ });
    });
    expect(document.activeElement).toBe(heading);
  });

  it("D13/D14 — Check again that leaves the state unchanged returns focus to the button the browser blurred", async () => {
    mockApi.preview.mockResolvedValueOnce(
      status({ state: "unreachable", url: "http://localhost:5174/" }),
    );
    let resolveCheck: (val: WorkspacePreviewStatus) => void = () => {};
    mockApi.preview.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveCheck = resolve;
      }),
    );
    renderSection();

    const checkBtn = await screen.findByRole("button", { name: "Check again" });
    checkBtn.focus();
    fireEvent.click(checkBtn);
    await waitFor(() => expect(checkBtn).toBeDisabled());
    // jsdom keeps focus on a disabled button (and ignores blur() on one);
    // Chromium drops it to <body>, reproduced here by removing a focused stand-in.
    const standIn = document.createElement("button");
    document.body.appendChild(standIn);
    standIn.focus();
    standIn.remove();
    expect(document.activeElement).toBe(document.body);

    await act(async () => {
      resolveCheck(status({ state: "unreachable", url: "http://localhost:5174/" }));
    });
    await waitFor(() => expect(checkBtn).not.toBeDisabled());
    expect(screen.getByRole("button", { name: "Check again" })).toBe(checkBtn);
    expect(document.activeElement).toBe(checkBtn);
  });
});
