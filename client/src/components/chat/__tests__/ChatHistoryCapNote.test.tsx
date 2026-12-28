/**
 * The chat archive at the server's cap (AC8).
 *
 * `list_chat_sessions` returns the 50 newest and says nothing about the rest
 * (server/loregarden/services/baxter_chat_service.py:350-361). That cap was
 * unreachable — 27 sessions in the busiest scope, measured 2026-12-04 — until
 * this ticket made every Home send create one. So the two surfaces that show
 * the archive have to stop truncating silently.
 *
 * Both are tested in one file because the defect is the *class*, not either
 * instance: `ChatHistoryRail` (in the dock, mounted globally and so present on
 * `/chat`) and `ChatHistorySidebar` (the chat page's own drawer) read the same
 * capped query, and a note in one of them leaves the other lying.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState, type ReactNode } from "react";

import { api, type BaxterChatSessionSummary } from "../../../api/client";
import { ChatHistoryRail } from "../ChatHistoryRail";
import { ChatHistorySidebar } from "../ChatHistorySidebar";

jest.mock("../../../api/client", () => {
  const actual = jest.requireActual("../../../api/client");
  return { ...actual, api: { ...actual.api, baxterChatSessions: jest.fn() } };
});

const mockedApi = api as jest.Mocked<typeof api>;

const CAP_NOTE = "Showing your 50 most recent conversations.";

/** `count` entries, newest first, as the server's listing hands them over. */
function listing(count: number): BaxterChatSessionSummary[] {
  return Array.from({ length: count }, (_, index) => ({
    id: `s${index}`,
    title: `Conversation ${index}`,
    message_count: 2,
    preview: `Last reply ${index}`,
    created_at: new Date(Date.parse("2026-12-04T10:00:00.000Z") - index * 60_000).toISOString(),
    updated_at: new Date(Date.parse("2026-12-04T10:00:00.000Z") - index * 60_000).toISOString(),
  }));
}

function Providers({ children }: { children: ReactNode }) {
  const [qc] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: false } } }));
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

function renderRail() {
  return render(
    <Providers>
      <div className="copilot-dock-rail">
        <ChatHistoryRail scope="loregarden" activeSessionId="s0" onSelectSession={() => {}} />
      </div>
    </Providers>,
  );
}

function renderSidebar() {
  return render(
    <Providers>
      <ChatHistorySidebar
        open
        onClose={() => {}}
        onOpenPrimitiveGallery={() => {}}
        scope="loregarden"
        activeSessionId="s0"
        onSelectSession={() => {}}
        onDeleteSession={() => {}}
      />
    </Providers>,
  );
}

const SURFACES = [
  { name: "ChatHistoryRail", render: renderRail },
  { name: "ChatHistorySidebar", render: renderSidebar },
] as const;

beforeEach(() => {
  jest.resetAllMocks();
});

describe.each(SURFACES)("$name at the archive's cap", ({ render: renderSurface }) => {
  it("says the list is the 50 most recent when exactly 50 come back", async () => {
    mockedApi.baxterChatSessions.mockResolvedValue(listing(50));

    renderSurface();

    expect(await screen.findByText(CAP_NOTE)).toBeInTheDocument();
    // One note for the list, not one per entry.
    expect(screen.getAllByText(CAP_NOTE)).toHaveLength(1);
  });

  /**
   * The boundary, and the mutant that matters: `>= 50` written as `> 0`, or the
   * note rendered unconditionally, would read as a truncation on every archive
   * anyone has ever had.
   */
  it("says nothing at 49, which is the whole archive", async () => {
    mockedApi.baxterChatSessions.mockResolvedValue(listing(49));

    renderSurface();

    expect(await screen.findByText("Conversation 48")).toBeInTheDocument();
    expect(screen.queryByText(CAP_NOTE)).not.toBeInTheDocument();
  });

  it("says nothing on a scope with one conversation", async () => {
    mockedApi.baxterChatSessions.mockResolvedValue(listing(1));

    renderSurface();

    expect(await screen.findByText("Conversation 0")).toBeInTheDocument();
    expect(screen.queryByText(CAP_NOTE)).not.toBeInTheDocument();
  });

  /** The empty copy is pinned unchanged, and is not the cap note's job. */
  it("keeps the empty copy, and no cap note, on an empty archive", async () => {
    mockedApi.baxterChatSessions.mockResolvedValue([]);

    renderSurface();

    expect(
      await screen.findByText(
        "No conversations yet. Ask Baxter something and it will be saved here.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(CAP_NOTE)).not.toBeInTheDocument();
  });

  /**
   * Weakness this kills: putting the note above the list. An operator reads the
   * note as the answer to "where is the conversation I had last month", and that
   * question is asked at the *bottom* of the list, not the top.
   */
  it("puts the note under the last entry, not above the first", async () => {
    mockedApi.baxterChatSessions.mockResolvedValue(listing(50));

    const { container } = renderSurface();
    const note = await screen.findByText(CAP_NOTE);
    const last = screen.getByText("Conversation 49");

    expect(
      note.compareDocumentPosition(last) & Node.DOCUMENT_POSITION_PRECEDING,
    ).toBeTruthy();
    expect(container).toContainElement(note);
  });

  /**
   * The listing arrives newest-first from the server; neither surface re-orders
   * it. Weakness this kills: sorting by title or id, which would put
   * "Conversation 0" first by luck on this fixture and break on real titles.
   */
  it("draws the entries in the order the listing gave them", async () => {
    const entries = listing(3);
    mockedApi.baxterChatSessions.mockResolvedValue(entries);

    renderSurface();

    await waitFor(() => expect(screen.getByText("Conversation 2")).toBeInTheDocument());
    const drawn = [...document.querySelectorAll("strong")].map((node) => node.textContent);
    expect(drawn.slice(0, 3)).toEqual([
      "Conversation 0",
      "Conversation 1",
      "Conversation 2",
    ]);
  });
});

/**
 * The sidebar's own search stays as it is (AC8), and the cap note is about the
 * *listing*, not about what a search narrowed it to.
 */
describe("ChatHistorySidebar's search is unchanged", () => {
  it("still filters by title and last reply, and the cap note goes with the full listing", async () => {
    mockedApi.baxterChatSessions.mockResolvedValue(listing(50));

    renderSidebar();
    const search = await screen.findByLabelText("Search chats");
    const panel = screen.getByRole("complementary", { name: "Chat history" });

    fireEvent.change(search, { target: { value: "Last reply 7" } });

    expect(within(panel).getByText("Conversation 7")).toBeInTheDocument();
    expect(within(panel).queryByText("Conversation 8")).not.toBeInTheDocument();
    // The cap describes what the server returned, which a search does not
    // change: 50 came back whether or not one of them is on screen.
    expect(within(panel).getByText(CAP_NOTE)).toBeInTheDocument();
  });
});
