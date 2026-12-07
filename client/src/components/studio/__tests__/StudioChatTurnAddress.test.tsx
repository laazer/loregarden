/**
 * The Artifacts tab's "Show in chat" leads to an image the operator sent, which
 * lives on a user turn. Only replies carried `data-message-id`, so the jump
 * found nothing and toasted "Card not in view" for every attached image.
 */

import { render } from "@testing-library/react";

import { useChatTurnThinking, type ChatTurnThinking } from "../../../hooks/useChatTurnThinking";
import { showChatMessage } from "../../../lib/chatJump";
import { useToastStore } from "../../../state/toastStore";
import { StudioChatMessages } from "../StudioChat";

jest.mock("../../../hooks/useChatTurnThinking", () => ({ useChatTurnThinking: jest.fn() }));

const IDLE_TURN: ChatTurnThinking = { content: "", answer: "", activity: "", plans: [], isStreaming: false };

beforeEach(() => {
  jest.mocked(useChatTurnThinking).mockReturnValue(IDLE_TURN);
  Element.prototype.scrollIntoView = jest.fn();
});

it("shows the user turn that sent an image, as it shows a reply", () => {
  const { container } = render(
    <StudioChatMessages
      messages={[
        { id: "u1", role: "user", content: "the sleeves should be short" },
        { id: "a1", role: "assistant", content: "Noted." },
      ]}
      onPrimitiveSubmit={jest.fn()}
    />,
  );
  const toasts = useToastStore.getState().toasts.length;

  showChatMessage("u1", container);

  expect(container.querySelector('[data-message-id="u1"]')).toHaveClass("lg-chat-turn--flash");
  expect(useToastStore.getState().toasts).toHaveLength(toasts);
});
