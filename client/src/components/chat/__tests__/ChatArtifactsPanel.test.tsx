import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import type { TicketVisuals } from "../../../api/reviewApi";
import { ChatArtifactsPanel, type TicketVisualsRead } from "../ChatArtifactsPanel";
import { chatArtifactItems } from "../chatVisuals";
import type { ChatMessageView } from "../chatUtils";
import { primitiveHistory } from "../primitiveHistory";

/**
 * blob-sprite-studio-190: six evidence artifacts carried screenshots and the
 * chat's Artifacts tab listed none of them; the two screenshot cards Baxter did
 * post were named by the ticket's UUID, and the operator's own images were
 * not listed at all.
 */
const TICKET = "8c79b959-8181-4f8b-8aba-0e33d5b38ce9";
const CHAT_SHOT = "a".repeat(32) + ".png";
const EVIDENCE_SHOT = "b".repeat(32) + ".png";

function thread(): ChatMessageView[] {
  return [
    {
      id: "a1",
      role: "assistant",
      content: "",
      parts: [{ primitive: "qa", interactive: true, items: [{ id: "scope", question: "Which sleeves?" }] }],
    },
    {
      id: "u1",
      role: "user",
      content: "the sleeves should be short",
      attachments: [
        { id: "att-1", name: "sleeves.png", mime: "image/png", size: 2048, kind: "image" },
        { id: "att-2", name: "notes.txt", mime: "text/plain", size: 20, kind: "text" },
      ],
    },
    {
      id: "a2",
      role: "assistant",
      content: "",
      parts: [{ primitive: "review_shots", ticket_id: TICKET, shots: [{ capture_id: CHAT_SHOT, caption: "Canonical v0015" }] }],
    },
  ];
}

function read(data: TicketVisuals | undefined, overrides: Partial<TicketVisualsRead> = {}): TicketVisualsRead {
  return { data, isPending: data === undefined, isError: false, isFetching: false, error: null, refetch: jest.fn(), ...overrides };
}

const EVIDENCE: TicketVisuals = {
  ticket_id: TICKET,
  items: [
    {
      artifact_id: "art-1",
      title: "Canonical drafts v0011–v0015 at 5x",
      created_at: "2026-12-01T10:00:00",
      screenshots: [{ capture_id: EVIDENCE_SHOT, caption: "v0015 front", scene: "" }],
    },
  ],
  unreadable: [],
};

function renderPanel(visuals: TicketVisualsRead, ticketId: string | null = TICKET) {
  const messages = thread();
  const items = chatArtifactItems(messages, primitiveHistory(messages), { scope: "global", sessionId: "s1" });
  return render(
    <MemoryRouter>
      <ChatArtifactsPanel items={items} ticketId={ticketId} visuals={visuals} onShowInChat={() => {}} onSubmit={() => {}} />
    </MemoryRouter>,
  );
}

describe("ChatArtifactsPanel", () => {
  it("lists Baxter's screenshots by caption and the operator's images among the cards, newest turn first", () => {
    renderPanel(read(EVIDENCE));

    const chat = within(screen.getByRole("list", { name: /artifacts in this chat/ }));
    const heads = chat.getAllByRole("button", { name: /in chat$/ }).map((button) => button.getAttribute("aria-label"));
    expect(heads).toEqual([
      "Show Screenshots Canonical v0015 in chat",
      "Show Your image sleeves.png in chat",
      "Show Question Which sleeves? in chat",
    ]);
    expect(chat.queryByText(TICKET)).not.toBeInTheDocument();
    expect(chat.getByRole("img", { name: "sleeves.png" })).toHaveAttribute(
      "src",
      expect.stringContaining("/sessions/s1/attachments/att-1"),
    );
    expect(chat.queryByText("notes.txt")).not.toBeInTheDocument();
  });

  it("shows the screenshots this ticket's stages attached, under their artifact's title", () => {
    renderPanel(read(EVIDENCE));

    const stages = within(screen.getByRole("list", { name: /screenshot sets from this ticket's stages/ }));
    expect(stages.getByText("Canonical drafts v0011–v0015 at 5x")).toBeInTheDocument();
    expect(stages.getByRole("img", { name: "v0015 front" })).toHaveAttribute(
      "src",
      expect.stringContaining(`/api/review/captures/${TICKET}/${EVIDENCE_SHOT}`),
    );
  });

  it("Visuals keeps only pictures, from the chat and from the ticket", () => {
    renderPanel(read(EVIDENCE));

    fireEvent.click(screen.getByRole("button", { name: /^Visuals/ }));

    expect(screen.getByRole("button", { name: /^Visuals/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: /Question Which sleeves\?/ })).not.toBeInTheDocument();
    expect(screen.getByRole("img", { name: "sleeves.png" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "v0015 front" })).toBeInTheDocument();
    // Two in the chat (a screenshot and an image) and one from a stage.
    expect(screen.getByRole("button", { name: /^Visuals/ })).toHaveTextContent("3");
  });

  it("says when no stage has attached a screenshot, and names an unreadable record with where to look", () => {
    renderPanel(read({ ticket_id: TICKET, items: [], unreadable: ["art-9"] }));

    expect(screen.getByText("No screenshots on this ticket yet")).toBeInTheDocument();
    expect(screen.getByText(/One evidence record's screenshots could not be read/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /outputs/ })).toHaveAttribute("href", `/tickets/${TICKET}/outputs`);
  });

  it("a first read that fails names the failure and can be retried", () => {
    const refetch = jest.fn(async () => undefined);
    renderPanel(read(undefined, { isPending: false, isError: true, error: new Error("server said no"), refetch }));

    expect(screen.getByRole("alert")).toHaveTextContent("Screenshots didn’t load");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(refetch).toHaveBeenCalled();
  });

  it("off a ticket there is no stages half and no read to wait on", () => {
    renderPanel(read(undefined, { isPending: true }), null);

    expect(screen.queryByText(/this ticket's stages/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Loading this ticket/)).not.toBeInTheDocument();
  });
});
