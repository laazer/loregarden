import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../api/client";
import type { TicketDetail } from "../../../api/client";
import type { SiblingClaim, SiblingClaimsView } from "../../../api/ticketEdgeApi";
import { findUsabilityProblems } from "../../../lib/usabilityCheck";
import { SharedFilesCard } from "../SharedFilesCard";

jest.mock("../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;
const TICKET = { id: "t1", external_id: "lg-t1" } as TicketDetail;

/** The empty state's copy, which a typed unavailable 200 must never reach. */
const EMPTY_COPY = /Claims no files yet/;

function sibling(n: number, overrides: Partial<SiblingClaim> = {}): SiblingClaim {
  return {
    ticket_id: `s${n}`,
    external_id: `lg-sib-${n}`,
    title: `Sibling ${n}`,
    state: "in_progress",
    ordered: false,
    paths: [{ path: "server/loregarden/services/land_ticket.py", source: "observed" }],
    ...overrides,
  };
}

/** A whole response body, so a test names only the fields it is about. */
function view(overrides: Partial<SiblingClaimsView> = {}): SiblingClaimsView {
  return {
    claimed_paths: 0,
    siblings: [],
    outcome: "empty",
    drops: {},
    siblings_considered: 0,
    siblings_contributing_no_claims: 0,
    ...overrides,
  };
}

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <SharedFilesCard ticket={TICKET} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function reply(body: SiblingClaimsView) {
  mockApi.siblingClaims.mockResolvedValue(body);
}

beforeEach(() => jest.clearAllMocks());

// --- the four outcomes, plus the failed request (R11.5) ---------------------

it("says a ticket claiming no files has nothing to compare yet", async () => {
  reply(view({ claimed_paths: 0, outcome: "empty" }));
  renderCard();

  expect(await screen.findByText(EMPTY_COPY)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Wait for/ })).not.toBeInTheDocument();
});

it("says no sibling shares the files, naming how many it claims", async () => {
  reply(view({ claimed_paths: 3, outcome: "empty", siblings_considered: 2 }));
  renderCard();

  expect(await screen.findByText("No open sibling shares its 3 files")).toBeInTheDocument();
});

it("at the largest live volume, lists every sibling with its files, folding past four", async () => {
  // Live on 2026-11-25: at most 11 overlap rows for one ticket, sharing up to 18 files.
  const many = Array.from({ length: 11 }, (_, i) => ({ path: `server/f${i}.py`, source: "planned" as const }));
  reply(
    view({
      claimed_paths: 14,
      outcome: "found",
      siblings_considered: 4,
      siblings: [sibling(1, { paths: many }), sibling(2), sibling(3), sibling(4, { ordered: true })],
    }),
  );
  const { container } = renderCard();

  const first = within(await screen.findByRole("list", { name: "Files shared with lg-sib-1" }));
  expect(first.getAllByRole("listitem")).toHaveLength(4);
  fireEvent.click(screen.getByRole("button", { name: "Show all 11 files" }));
  expect(first.getAllByRole("listitem")).toHaveLength(11);
  expect(screen.getByText("3 not ordered")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Sibling 1" })).toHaveAttribute("href", expect.stringContaining("s1"));
  expect(findUsabilityProblems(container)).toEqual([]);
});

it("names how the sibling claims each file, in words", async () => {
  reply(
    view({
      claimed_paths: 2,
      outcome: "found",
      siblings_considered: 1,
      siblings: [
        sibling(1, {
          paths: [
            { path: "a.py", source: "observed" },
            { path: "b.py", source: "declared" },
            { path: "c.py", source: "planned" },
          ],
        }),
      ],
    }),
  );
  renderCard();

  const files = within(await screen.findByRole("list", { name: "Files shared with lg-sib-1" }));
  expect(files.getAllByRole("listitem").map((li) => li.textContent)).toEqual([
    "a.pychanged",
    "b.pyabout to change",
    "c.pyplanned",
  ]);
});

it("Wait for it links this ticket to wait for the sibling, once, and refreshes the card", async () => {
  reply(view({ claimed_paths: 1, outcome: "found", siblings_considered: 1, siblings: [sibling(1)] }));
  let settle: (detail: TicketDetail) => void = () => {};
  mockApi.addDependency.mockReturnValue(new Promise((resolve) => (settle = resolve)));
  renderCard();

  const wait = await screen.findByRole("button", { name: "Wait for lg-sib-1 to land before this ticket runs" });
  fireEvent.click(wait);

  await waitFor(() => expect(mockApi.addDependency).toHaveBeenCalledWith("t1", "s1"));
  expect(screen.getByRole("button", { name: /Wait for lg-sib-1/ })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: /Wait for lg-sib-1/ }));
  reply(
    view({
      claimed_paths: 1,
      outcome: "found",
      siblings_considered: 1,
      siblings: [sibling(1, { ordered: true })],
    }),
  );
  settle(TICKET);
  expect(await screen.findByText("Ordered")).toBeInTheDocument();
  expect(mockApi.addDependency).toHaveBeenCalledTimes(1);
});

it("an ordered sibling offers no Wait", async () => {
  reply(
    view({
      claimed_paths: 1,
      outcome: "found",
      siblings_considered: 1,
      siblings: [sibling(1, { ordered: true })],
    }),
  );
  renderCard();

  expect(await screen.findByText("Ordered")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Wait for/ })).not.toBeInTheDocument();
});

it("a failed request says so where the answer would be, and retries", async () => {
  mockApi.siblingClaims.mockRejectedValueOnce(new Error("database is locked"));
  renderCard();

  expect(await screen.findByRole("alert")).toHaveTextContent("Shared files didn’t load");
  reply(view());
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText(EMPTY_COPY)).toBeInTheDocument();
});

// --- R11: the Unavailable branch -------------------------------------------
//
// The defect this removes: `claims.data.claimed_paths === 0` is the card's
// second branch, so a 200 carrying `outcome: "unavailable"` and
// `claimed_paths: 0` renders "Claims no files yet" — an operator reads a check
// that did not run as "no collision". 123 of 339 operative plans are in that
// state (read-only, 2026-12-07).

function unavailable(overrides: Partial<SiblingClaimsView> = {}): SiblingClaimsView {
  return view({
    claimed_paths: 0,
    outcome: "unavailable",
    drops: { plan_names_no_files: 1 },
    siblings_considered: null,
    siblings_contributing_no_claims: null,
    ...overrides,
  });
}

it("renders the Unavailable copy and never the empty copy on a typed unavailable 200", async () => {
  reply(unavailable());
  renderCard();

  expect(await screen.findByText(/Could not check which siblings share this ticket's files/)).toBeInTheDocument();
  expect(screen.queryByText(EMPTY_COPY)).not.toBeInTheDocument();
  expect(screen.queryByText(/any of the 0 files/)).not.toBeInTheDocument();
});

it("branches on the outcome, not on claimed_paths, so a claiming ticket is Unavailable too", async () => {
  // `claimed_paths` is no longer the state signal: a non-zero count under an
  // unavailable outcome must not fall through to the sibling list either.
  reply(unavailable({ claimed_paths: 7 }));
  renderCard();

  expect(await screen.findByText(/Could not check which siblings share this ticket's files/)).toBeInTheDocument();
  expect(screen.queryByText(/any of the 7 files/)).not.toBeInTheDocument();
  expect(screen.queryByRole("list")).not.toBeInTheDocument();
});

it("announces Unavailable as a status, leaving role=alert to the failed request", async () => {
  reply(unavailable());
  renderCard();

  expect(await screen.findByRole("status")).toHaveTextContent(/Could not check/);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("offers Try again and deliberately no Dismiss on an Unavailable result", async () => {
  // error_state.dismissible is a decided false (UX record 9b587167, read by
  // services/ux_answers._declines): dismissing "could not check" leaves a card
  // an operator reads as "no collision", the regression this ticket removes.
  reply(unavailable());
  renderCard();

  expect(await screen.findByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: /Dismiss/i })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Hide|Close/i })).not.toBeInTheDocument();
});

it("Try again refetches, and reads Checking… disabled while the refetch is outstanding", async () => {
  mockApi.siblingClaims.mockResolvedValueOnce(unavailable());
  renderCard();

  const retry = await screen.findByRole("button", { name: "Try again" });
  let settle: (body: SiblingClaimsView) => void = () => {};
  mockApi.siblingClaims.mockReturnValueOnce(new Promise((resolve) => (settle = resolve)));
  fireEvent.click(retry);

  const checking = await screen.findByRole("button", { name: /Checking/ });
  expect(checking).toBeDisabled();
  fireEvent.click(checking);
  settle(view({ claimed_paths: 0, outcome: "empty" }));
  expect(await screen.findByText(EMPTY_COPY)).toBeInTheDocument();
  // Two calls: the first render and the one retry. A disabled control cannot
  // fire the refetch twice.
  expect(mockApi.siblingClaims).toHaveBeenCalledTimes(2);
});

it("names the cause the result carried, not one generic sentence", async () => {
  reply(unavailable({ drops: { plan_names_no_files: 1 } }));
  const { unmount } = renderCard();
  const named = (await screen.findByRole("status")).textContent ?? "";
  unmount();

  reply(unavailable({ drops: { sibling_enumeration_failed: 1 } }));
  renderCard();
  const other = (await screen.findByRole("status")).textContent ?? "";

  expect(named).not.toEqual(other);
});

it("renders nothing at all while the first answer is outstanding", () => {
  mockApi.siblingClaims.mockReturnValue(new Promise(() => {}));
  const { container } = renderCard();

  // "Render nothing" under the 200ms p95 threshold in the UX record; a
  // skeleton here would be a flash on an indexed read.
  expect(container).toBeEmptyDOMElement();
});

// --- R7.3: no client code supplies a zero the server declined to guess ------

it("no client code coerces siblings_considered with ?? 0 or || 0", () => {
  const offenders: string[] = [];
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir)) {
      const full = join(dir, entry);
      if (statSync(full).isDirectory()) {
        walk(full);
        continue;
      }
      if (!/\.(ts|tsx)$/.test(entry)) continue;
      const text = readFileSync(full, "utf8");
      if (/siblings_considered\s*(\?\?|\|\|)\s*0/.test(text)) offenders.push(full);
      if (/siblings_contributing_no_claims\s*(\?\?|\|\|)\s*0/.test(text)) offenders.push(full);
    }
  };
  walk(join(__dirname, "..", "..", ".."));

  // `null` means the siblings could not be counted; `0` means there are none.
  // `?? 0` turns the first into the second and is the defect R7 forbids.
  expect(offenders).toEqual([]);
});
