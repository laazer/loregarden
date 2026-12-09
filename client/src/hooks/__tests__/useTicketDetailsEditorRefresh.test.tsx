/**
 * lg-work-model-2935 AC3 (UX-R1) — the board is stale the moment a hold clears.
 *
 * The operator meets the "Add criteria" clear action ON A BOARD TILE, saves
 * criteria in the dialog it opens, and then looks back at the tile. The hold is
 * derived server-side, so the hint can only go away on a refetched read — and
 * the board is keyed `["tickets", "initiative-board", id]`
 * (`lib/initiativeBoard.ts:28-30`), which `useTicketDetailsEditor.refresh()`
 * does not invalidate. Its `refetchInterval` is 30s, so the operator watches a
 * hold they just cleared for up to half a minute.
 *
 * The precedent is `useTicketWork.ts:158-162`, which invalidates `["ticket",
 * id]`, `["tickets"]` and `["ticket-tree"]` after every write.
 *
 * WHY AT THE HOOK AND NOT ON THE BOARD: `TicketAttention` and the board tile
 * both take their ticket as a PROP. A component-level "save, then the hint
 * disappears" test would be asserting that the harness re-rendered with fresh
 * data, which is the test's own doing. The invalidated key set is the thing
 * that is wrong, so that is what is asserted.
 *
 * Every assertion reads query state, never a spy on `invalidateQueries`: what
 * matters is that the board's cache entry is stale, not which call made it so.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

import { api } from "../../api/client";
import type { TicketDetail } from "../../api/client";
import type { TicketDetailsSaveDraft } from "../../components/TicketDetailsModal";
import { boardQueryKey } from "../../lib/initiativeBoard";
import { useTicketDetailsEditor } from "../useTicketDetailsEditor";

jest.mock("../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

const UUID = "11111111-2222-3333-4444-555555555555";
const SHAREABLE = "lg-work-model-2935";
const INITIATIVE = "init-planning-that-7";

/** The held row the dialog was opened on: no criteria, so a hold is derived. */
function held(over: Partial<TicketDetail> = {}): TicketDetail {
  return {
    id: UUID,
    external_id: SHAREABLE,
    title: "Runnable is derived",
    state: "backlog",
    revision: 826,
    description: "",
    acceptance_criteria: [],
    checked_acceptance_criteria: [],
    tags: [],
    priority: 2,
    start_hold: {
      codes: ["no_criteria"],
      reasons: { no_criteria: "It has no success criteria, so nothing says when it is done." },
      clear_action: "add_criteria",
    },
    ...over,
  } as unknown as TicketDetail;
}

/** The draft a criteria save submits: one criterion where there were none. */
function draft(): TicketDetailsSaveDraft {
  const row = held();
  return {
    title: row.title,
    description: "",
    acceptanceCriteria: ["The importer refuses a deck with no cards."],
    checkedAcceptanceCriteria: [],
    tags: [],
    state: "backlog",
    priority: 2,
    seed: {
      revision: 826,
      fields: {
        title: row.title,
        description: "",
        acceptanceCriteria: [],
        checkedAcceptanceCriteria: [],
        tags: [],
        state: "backlog",
        priority: 2,
      },
    },
  } as unknown as TicketDetailsSaveDraft;
}

/**
 * A client holding the three caches the assertions care about, each primed
 * through `fetchQuery` so it has real state (a `setQueryData` entry is already
 * marked fresh and would answer `isInvalidated` the same way, but never
 * exercises the stale path).
 *
 * `["chat-sessions"]` is the unrelated cache: it is the control that tells a
 * targeted invalidation apart from `invalidateQueries()` with no key at all,
 * which would satisfy every other assertion in this file.
 */
async function primedClient() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  await client.fetchQuery({ queryKey: boardQueryKey(INITIATIVE), queryFn: () => ["board rows"] });
  await client.fetchQuery({ queryKey: ["tickets"], queryFn: () => ["ticket list rows"] });
  await client.fetchQuery({ queryKey: ["chat-sessions"], queryFn: () => ["a chat"] });
  return client;
}

function wrapper(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

async function renderEditor(openedWith: string = UUID) {
  const client = await primedClient();
  const view = renderHook(() => useTicketDetailsEditor(openedWith, true), {
    wrapper: wrapper(client),
  });
  await waitFor(() => expect(view.result.current.ticket).not.toBeNull());
  return { client, ...view };
}

function invalidated(client: QueryClient, key: readonly unknown[]): boolean {
  return client.getQueryState(key)?.isInvalidated === true;
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.ticket = jest.fn().mockResolvedValue(held());
  mockApi.updateTicket = jest.fn().mockResolvedValue(held({ acceptance_criteria: ["one"] }));
});

describe("AC3 — refresh() reaches the board's cache", () => {
  it("marks the board query stale after a read-mode check-off", async () => {
    // `saveChecks` is the one write whose whole refetch is `refresh()` —
    // `save` happens to invalidate `["tickets"]` inline as well, so it would
    // pass against an unfixed `refresh()`. This is the assertion that fails
    // today: refresh() invalidates `["ticket", id]` only.
    const { client, result } = await renderEditor();

    await result.current.saveChecks(["one"]);

    await waitFor(() => expect(invalidated(client, boardQueryKey(INITIATIVE))).toBe(true));
  });

  it("marks the board query stale after a criteria save", async () => {
    // The flow the criterion actually describes: the operator reached the
    // dialog from the tile's own Add criteria.
    const { client, result } = await renderEditor();

    await result.current.save(draft());

    await waitFor(() => expect(invalidated(client, boardQueryKey(INITIATIVE))).toBe(true));
  });

  it("still refetches this ticket's own query", async () => {
    // MUTANT KILLED: swapping `["ticket", ticketId]` for `["tickets"]` rather
    // than adding it passes both tests above while the dialog itself, the
    // ticket page and the attention strip all keep showing the stale row.
    //
    // Asserted as a REFETCH, not as `isInvalidated`: this key has a live
    // observer (the hook itself), so react-query refetches it at once and
    // clears the flag. An `isInvalidated` assertion here fails against a
    // CORRECT implementation — measured, before and after the one-line fix —
    // which is the kind of test that sends an implementer after a phantom.
    const { result } = await renderEditor();
    expect(mockApi.ticket).toHaveBeenCalledTimes(1);

    await result.current.saveChecks(["one"]);

    await waitFor(() => expect(mockApi.ticket).toHaveBeenCalledTimes(2));
    expect(mockApi.ticket).toHaveBeenLastCalledWith(UUID);
  });

  it("invalidates both ids when the pane was opened by the shareable id", async () => {
    // `["ticket", "lg-work-model-2935"]` is the key the pane reads under, and
    // `["ticket", uuid]` is the key the ticket page reads under. Both are the
    // same row and both have to go stale, or whichever surface the operator
    // looks at next is the one that is wrong.
    //
    // The pane's own key is the ACTIVE one, so it is asserted as a refetch for
    // the reason the test above gives; the uuid key has no observer, so its
    // `isInvalidated` is the assertable half.
    const { client, result } = await renderEditor(SHAREABLE);
    expect(mockApi.ticket).toHaveBeenCalledTimes(1);

    await result.current.saveChecks(["one"]);

    await waitFor(() => expect(mockApi.ticket).toHaveBeenCalledTimes(2));
    expect(mockApi.ticket).toHaveBeenLastCalledWith(SHAREABLE);
    expect(invalidated(client, ["ticket", UUID])).toBe(true);
    expect(invalidated(client, boardQueryKey(INITIATIVE))).toBe(true);
  });

  it("invalidates the plain ticket-list query too, not only the board's key", async () => {
    // MUTANT KILLED: hardcoding `boardQueryKey(...)` — or
    // `["tickets", "initiative-board"]` — satisfies the board tests above and
    // leaves every other `["tickets", …]` reader stale-blind. The criterion
    // names the PREFIX, which is what the useTicketWork precedent invalidates.
    const { client, result } = await renderEditor();

    await result.current.saveChecks(["one"]);

    await waitFor(() => expect(invalidated(client, ["tickets"])).toBe(true));
  });

  it("leaves a cache that has nothing to do with this ticket alone", async () => {
    // MUTANT KILLED: `qc.invalidateQueries()` with no key at all passes every
    // assertion above by invalidating the entire cache — including a live chat
    // session, every workspace list and every run poll on screen.
    const { client, result } = await renderEditor();

    await result.current.saveChecks(["one"]);

    await waitFor(() => expect(invalidated(client, ["tickets"])).toBe(true));
    expect(invalidated(client, ["chat-sessions"])).toBe(false);
  });
});

describe("AC3 — nothing clears a hold optimistically", () => {
  it("does not touch the board's cached rows, so the hint survives until a refetch", async () => {
    // The hold is DERIVED server-side. Editing the cached summaries to drop it
    // would un-hold a piece the server still holds — a save can be refused, a
    // criterion can be whitespace the server trims back to none. Invalidation
    // is the whole mechanism: the DATA may only change when a read says so.
    const { client, result } = await renderEditor();
    const before = client.getQueryData(boardQueryKey(INITIATIVE));

    await result.current.saveChecks(["one"]);

    await waitFor(() => expect(invalidated(client, boardQueryKey(INITIATIVE))).toBe(true));
    expect(client.getQueryData(boardQueryKey(INITIATIVE))).toBe(before);
  });

  it("keeps the hold on the ticket's own cached row when the refetch still holds it", async () => {
    // A refetch that comes back STILL carrying no_criteria keeps the hold. The
    // server is the only authority on whether the hold cleared, and a save that
    // landed is not the same fact as a piece now being runnable.
    const stillHeld = held({ acceptance_criteria: [] });
    mockApi.updateTicket = jest.fn().mockResolvedValue(stillHeld);
    const { client, result } = await renderEditor();

    await result.current.saveChecks([]);

    await waitFor(() =>
      expect((client.getQueryData(["ticket", UUID]) as TicketDetail | undefined)?.start_hold).not
        .toBeNull(),
    );
    expect((client.getQueryData(["ticket", UUID]) as TicketDetail).start_hold!.codes).toEqual([
      "no_criteria",
    ]);
  });
});
