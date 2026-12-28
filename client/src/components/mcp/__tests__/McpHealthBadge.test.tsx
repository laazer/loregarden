/**
 * The MCP health badge's five arms, and the detail pane's remedy.
 *
 * lg-code-knowledge-1335, criteria 11 and 12. The badge answers: "did this
 * server answer, and if it did not, was that the server's fault or ours?"
 * Today it has three arms — never checked, ok, and one `mcp-health--bad` that
 * prints `last_health_error` — so a timeout ("No response within 8.0s") and a
 * refused handshake ("Did not answer an MCP initialize") reach the operator as
 * the same red badge with different prose, and the remedies are opposite: fix
 * the environment, or fix the registration.
 *
 * Measured live 2026-11-24: `mcp_servers` holds 0 rows while `mcp_tool_calls`
 * holds 33,919. The badge therefore renders for no row in production today and
 * the page's "Nothing to route yet." empty state is what an operator sees. The
 * arms are specified for the ≤6-server case the switchboard is built for; no
 * volume handling is added, and no test here infers volume behaviour from a
 * fixture.
 *
 * **Every arm is chosen from the outcome field alone.** The hostile fixtures
 * below pair a benign outcome with alarming `last_health_error` prose, and
 * vice versa, so an implementation that matches on the prose cannot pass.
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { McpHealthBadge } from "../McpHealthBadge";
import { McpServerDetail } from "../McpServerDetail";
import { switchboardServers } from "../mcpRouting";
import { mcpServer } from "../../../test/mcpFixtures";
import { renderWithRouter } from "../../../test/renderWithRouter";

// `McpServerDetail` renders `McpActivityFeed`, which calls `useQuery`, so the
// pane needs a QueryClient. The badge itself needs nothing.
jest.mock("../../../api/client", () => ({
  api: {
    mcpTelemetry: async () => ({
      by_server: {},
      by_decision: {},
      per_server: {},
      window_minutes: 60,
      calls_per_min: 0,
      recent: [],
    }),
  },
}));

const CHECKED = "2026-11-24T12:00:00Z";

/** A checked server with the given outcome. `last_health_ok` is derived
 *  server-side, so it is supplied consistently rather than independently. */
function checked(outcome: string, overrides: Parameters<typeof mcpServer>[0] = {}) {
  return mcpServer({
    last_checked_at: CHECKED,
    last_health_outcome: outcome,
    last_health_ok: outcome === "answered",
    last_health_latency_ms: 120,
    ...overrides,
  });
}

const badge = () => document.querySelector(".mcp-health")!;

describe("the five arms", () => {
  it("says a server answered, and how fast", () => {
    render(<McpHealthBadge server={checked("answered")} />);

    expect(badge()).toHaveClass("mcp-health--ok");
    expect(badge()).toHaveTextContent("answered · 120ms");
  });

  it("is the unknown arm, not a verdict, when nobody has checked", () => {
    render(<McpHealthBadge server={mcpServer()} />);

    // Unchanged behaviour, pinned because the outcome column defaults to
    // `not_recorded` and the obvious implementation now has two ways to reach
    // this arm. A server nobody has checked is an open question.
    expect(badge()).toHaveClass("mcp-health--unknown");
    expect(badge()).toHaveTextContent("never checked");
  });

  it.each([
    ["http_error", "HTTP 502"],
    ["not_json_rpc", "Response was not JSON-RPC"],
    ["refused_initialize", "Did not answer an MCP initialize"],
  ])("calls %s a bad answer from the server", (outcome, prose) => {
    render(<McpHealthBadge server={checked(outcome, { last_health_error: prose })} />);

    // Definitive: the server is reachable and answered wrongly, so the
    // remedy is the registration. Copy names what was wrong with the answer.
    expect(badge()).toHaveClass("mcp-health--bad");
    expect(badge()).not.toHaveClass("mcp-health--ok");
  });

  it.each([
    ["timed_out", "No response within 8.0s"],
    ["command_not_found", "Command not found: mcp-thing"],
    ["credential_missing", "GITHUB_MCP_TOKEN is not set where Loregarden runs"],
    ["transport_error", "Check failed: boom"],
    ["not_configured", "No URL configured"],
  ])("separates %s as having reached no verdict", (outcome, prose) => {
    render(<McpHealthBadge server={checked(outcome, { last_health_error: prose })} />);

    // Its own class and copy, separated from the arm above because the remedy
    // is to fix the environment, not the server — which is the whole reason
    // `GateOutcome.reached_no_verdict` exists one module over.
    expect(badge()).toHaveTextContent(/no verdict/i);
    expect(badge()).not.toHaveClass("mcp-health--ok");
    expect(badge()).not.toHaveClass("mcp-health--bad");
  });

  it("names the cause beside 'no verdict'", () => {
    render(
      <McpHealthBadge
        server={checked("timed_out", { last_health_error: "No response within 8.0s" })}
      />,
    );

    // Criterion 11 pins the shape 'no verdict — <cause>': the arm alone does
    // not tell the operator which part of the environment to look at.
    expect(badge()).toHaveTextContent(/no verdict\s*—/);
  });

  it("gives a row checked before the outcome column existed the unknown styling", () => {
    render(
      <McpHealthBadge
        server={checked("not_recorded", {
          last_health_ok: false,
          last_health_error: "No response within 8.0s",
        })}
      />,
    );

    // The backfill writes this arm for every pre-existing row and must never
    // guess a cause from the stored prose — so the badge must not either. It
    // is the unknown arm, never the ok one, and never a cause.
    expect(badge()).toHaveClass("mcp-health--unknown");
    expect(badge()).not.toHaveClass("mcp-health--ok");
    expect(badge()).not.toHaveTextContent("8.0s");
    expect(badge()).not.toHaveTextContent(/no verdict/i);
  });

  it("gives a pre-column row that was recorded ok the unknown styling too", () => {
    render(
      <McpHealthBadge
        server={checked("not_recorded", { last_health_ok: true, last_health_error: "" })}
      />,
    );

    // The trap: `last_health_ok` survives on those rows and is `1` for the
    // ones that passed. Reading it would make an unrecorded outcome render as
    // "answered · 120ms" — a claim from a check whose cause nothing recorded.
    expect(badge()).toHaveClass("mcp-health--unknown");
    expect(badge()).not.toHaveClass("mcp-health--ok");
  });

  it("ages the result, because a stale pass is not a current one", () => {
    // Ported from the superseded `components/__tests__/McpHealthBadge.test.tsx`,
    // whose other three tests chose the arm from `last_health_ok` — the
    // behaviour criterion 11 replaces. The ageing is orthogonal to the arms
    // and is the one assertion there worth keeping.
    const twoHoursAgo = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString();
    render(<McpHealthBadge server={checked("answered", { last_checked_at: twoHoursAgo })} />);

    expect(badge()).toHaveTextContent(/2h ago/);
  });

  it("gives the five arms five distinct appearances", () => {
    const classes = new Set<string>();
    const texts = new Set<string>();
    for (const server of [
      checked("answered"),
      checked("http_error", { last_health_error: "HTTP 502" }),
      checked("timed_out", { last_health_error: "No response within 8.0s" }),
      mcpServer(),
      checked("not_recorded"),
    ]) {
      const { unmount } = render(<McpHealthBadge server={server} />);
      classes.add(badge().className);
      texts.add(badge().textContent ?? "");
      unmount();
    }

    // "Textually and visually distinct, none reading as healthy but the
    // first." Never-checked and outcome-not-recorded share the unknown
    // STYLING by design, so the class set is four and the copy set is five —
    // asserted separately rather than conflated.
    expect(classes.size).toBe(4);
    expect(texts.size).toBe(5);
  });
});

describe("the arm is chosen from the outcome and nothing else", () => {
  it("does not read a timeout out of the error prose", () => {
    // A definitive content failure whose prose happens to mention a timeout:
    // a server that answered with "upstream timed out" in its JSON-RPC error.
    render(
      <McpHealthBadge
        server={checked("refused_initialize", {
          last_health_error: "No response within 8.0s from upstream",
        })}
      />,
    );

    expect(badge()).toHaveClass("mcp-health--bad");
    expect(badge()).not.toHaveTextContent(/no verdict/i);
  });

  it("does not read health out of an empty error", () => {
    // `last_health_error` is empty when a check passed, so emptiness reads as
    // healthy to any prose-based implementation. Here the outcome says the
    // command was not found and the prose was lost.
    render(<McpHealthBadge server={checked("command_not_found", { last_health_error: "" })} />);

    expect(badge()).not.toHaveClass("mcp-health--ok");
    expect(badge()).toHaveTextContent(/no verdict/i);
  });

  it("does not fall back to last_health_ok when the outcome disagrees", () => {
    // The two cannot disagree once `ok` is derived server-side, but a stale
    // cached payload or a hand-written fixture can produce it — and the badge
    // must follow the field criterion 11 names.
    render(<McpHealthBadge server={checked("timed_out", { last_health_ok: true })} />);

    expect(badge()).not.toHaveClass("mcp-health--ok");
  });
});

describe("criterion 12: the badge adds no tabstop and hides nothing in a title", () => {
  it.each([
    ["answered", {}],
    ["timed_out", { last_health_error: "No response within 8.0s" }],
    ["http_error", { last_health_error: "HTTP 502" }],
    ["not_recorded", {}],
  ])("keeps %s out of the tab order", (outcome, overrides) => {
    render(<McpHealthBadge server={checked(outcome, overrides)} />);

    // It is a span inside an already-clickable row.
    expect(badge().tagName).toBe("SPAN");
    expect(badge()).not.toHaveAttribute("tabindex");
  });

  it("puts the failure's meaning in text or an aria-label, not only in title", () => {
    render(
      <McpHealthBadge
        server={checked("http_error", { last_health_error: "HTTP 502" })}
      />,
    );

    // `McpHealthBadge.tsx:38` currently puts the failure text only in
    // `title`, which no keyboard reaches. The reachable name must carry it.
    const reachable = `${badge().textContent ?? ""} ${badge().getAttribute("aria-label") ?? ""}`;
    expect(reachable).toMatch(/502/);
  });

  it("names every arm for a screen reader without relying on a colour class", () => {
    for (const [outcome, overrides] of [
      ["timed_out", { last_health_error: "No response within 8.0s" }],
      ["not_recorded", {}],
    ] as const) {
      const { unmount } = render(<McpHealthBadge server={checked(outcome, overrides)} />);
      const reachable = `${badge().textContent ?? ""} ${badge().getAttribute("aria-label") ?? ""}`;
      expect(reachable.trim()).not.toBe("");
      unmount();
    }
  });
});

describe("mcpRouting reads the outcome too", () => {
  it("reports health from the outcome rather than the derived bool", () => {
    const [, answered, timedOut, unrecorded] = switchboardServers([
      checked("answered"),
      checked("timed_out", { last_health_ok: true }),
      checked("not_recorded", { last_health_ok: true }),
    ]);

    // `mcpRouting.ts:275` reads `server.last_health_ok` behind a
    // `last_checked_at` guard, so a checked-but-unrecorded row claims health.
    // Repointed to the outcome in the same change (criterion 11).
    expect(answered.healthy).toBe(true);
    expect(timedOut.healthy).toBe(false);
    expect(unrecorded.healthy).toBeNull();
  });

  it("still reports an unchecked server as an open question", () => {
    const [, unchecked] = switchboardServers([mcpServer()]);

    expect(unchecked.healthy).toBeNull();
  });
});

describe("criterion 12: the detail pane's check button", () => {
  function renderDetail(overrides: { isChecking?: boolean; onCheckHealth?: () => void } = {}) {
    const onCheckHealth = overrides.onCheckHealth ?? jest.fn();
    renderWithRouter(
      <McpServerDetail
        server={checked("timed_out", { last_health_error: "No response within 8.0s" })}
        activity={undefined}
        onCheckHealth={onCheckHealth}
        onEdit={() => {}}
        onRemove={() => {}}
        isChecking={overrides.isChecking ?? false}
        isRemoving={false}
      />,
    );
    return onCheckHealth;
  }

  it("is the remedy for the transient arm, and is reachable by name", async () => {
    const onCheckHealth = renderDetail();

    // Criterion 11: the action the badge's reached-no-verdict arm leads to.
    // Labelled "Check now" (McpServerDetail.tsx:52), not "Check health".
    await userEvent.click(screen.getByRole("button", { name: "Check now" }));

    expect(onCheckHealth).toHaveBeenCalledTimes(1);
  });

  it("is disabled while a check is running, which is what stops a double fire", () => {
    renderDetail({ isChecking: true });

    const button = screen.getByRole("button", { name: /check/i });
    expect(button).toBeDisabled();
  });

  it("says a check is running rather than only greying out", () => {
    renderDetail({ isChecking: true });

    // Criterion 12: the disabled state carries an accessible name saying a
    // check is running. A greyed button with the same name tells a screen
    // reader nothing about why it will not respond.
    expect(screen.getByRole("button", { name: /checking/i })).toBeDisabled();
  });

  it("cannot be fired twice while the first check is in flight", async () => {
    const onCheckHealth = renderDetail({ isChecking: true });

    await userEvent.click(screen.getByRole("button", { name: /check/i }));

    expect(onCheckHealth).not.toHaveBeenCalled();
  });

  it("shows the badge's arm in the pane as well as in the row", () => {
    renderDetail();

    // The pane renders `McpHealthBadge`, so the operator sees the same arm
    // beside the control that remedies it rather than having to go back.
    expect(document.querySelector(".mcp-health")).toHaveTextContent(/no verdict/i);
  });
});
