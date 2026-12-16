/**
 * Baxter's multiple-choice question: options the operator clicks instead of
 * typing, sent back into the same conversation, answered once.
 */

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { useChatTurnThinking, type ChatTurnThinking } from "../../../../hooks/useChatTurnThinking";
import { sendCardAnswer } from "../../../../lib/chatSession";
import { useToastStore } from "../../../../state/toastStore";
import { StudioChatMessages } from "../../../studio/StudioChat";
import type { ChatMessageView } from "../../chatUtils";
import { QAPrimitive } from "../QAPrimitive";
import type { QAItem, QAPart } from "../types";

jest.mock("../../../../hooks/useChatTurnThinking", () => ({ useChatTurnThinking: jest.fn() }));

const IDLE_TURN: ChatTurnThinking = { content: "", answer: "", activity: "", plans: [], isStreaming: false };

beforeEach(() => {
  jest.mocked(useChatTurnThinking).mockReturnValue(IDLE_TURN);
  useToastStore.getState().clear();
});

const STUCK: QAItem = {
  id: "next",
  question: "What should I do with the stuck run?",
  options: [
    { label: "Restart", description: "Re-run the stage from scratch" },
    { label: "Skip" },
    { label: "Wait" },
  ],
};

const card = (items: QAItem[]): QAPart => ({ primitive: "qa", title: "How should I unstick it?", items });

const ANSWER_RESTART = "1. What should I do with the stuck run?\nAnswer: Restart";

/** A promise the test settles by hand, to hold a send in flight. */
function deferred() {
  let resolve!: () => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<void>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function options() {
  return within(screen.getByRole("group", { name: STUCK.question })).getAllByRole("button");
}

describe("a choice question", () => {
  it("offers each option as a button in a group named by the question", () => {
    render(<QAPrimitive part={card([STUCK])} onSubmit={jest.fn()} />);

    expect(options().map((button) => button.textContent)).toEqual([
      "RestartRe-run the stage from scratch",
      "Skip",
      "Wait",
    ]);
    // One question: a press is the answer, so there is nothing to Send.
    expect(screen.queryByRole("button", { name: /send/i })).toBeNull();
  });

  it("sends the picked option into the chat and settles to answered", async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<QAPrimitive part={card([STUCK])} onSubmit={onSubmit} />);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Restart/ }));
    });

    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith(ANSWER_RESTART);
    expect(screen.queryByRole("group", { name: STUCK.question })).toBeNull();
    expect(screen.getByText("Restart")).toHaveClass("lg-primitive-qa-answer");
    expect(screen.getByText("Answers sent")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Answer sent.");
  });

  it("holds every option while the answer is in flight, so a second press sends nothing", async () => {
    const send = deferred();
    const onSubmit = jest.fn(() => send.promise);
    render(<QAPrimitive part={card([STUCK])} onSubmit={onSubmit} />);

    fireEvent.click(screen.getByRole("button", { name: /Restart/ }));
    fireEvent.click(screen.getByRole("button", { name: /Skip/ }));

    expect(onSubmit).toHaveBeenCalledTimes(1);
    for (const button of options()) expect(button).toBeDisabled();
    expect(screen.getByText("Sending…")).toBeInTheDocument();

    await act(async () => send.resolve());
    expect(screen.getByText("Answers sent")).toBeInTheDocument();
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("toasts a refused answer and asks again", async () => {
    const onSubmit = jest
      .fn()
      .mockRejectedValue(new Error("This question was already answered. Your earlier reply is the one the agent continued from."));
    render(<QAPrimitive part={card([STUCK])} onSubmit={onSubmit} />);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Restart/ }));
    });

    const [toast] = useToastStore.getState().toasts;
    expect(toast).toMatchObject({ tone: "error", title: "Send message failed" });
    expect(toast.message).toContain("already answered");
    // The press is dropped, not held as a draft: the options are back and live.
    for (const button of options()) expect(button).toBeEnabled();
    expect(screen.queryByText("Answers sent")).toBeNull();
  });

  it("goes read-only once the thread shows a reply after it", () => {
    render(<QAPrimitive part={card([STUCK])} onSubmit={jest.fn()} laterUserReply={{ text: "Skip it" }} />);

    expect(screen.queryByRole("group", { name: STUCK.question })).toBeNull();
    expect(screen.getByText("Answered in the thread")).toBeInTheDocument();
  });

  it("is reached and answered from the keyboard", async () => {
    const user = userEvent.setup();
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<QAPrimitive part={card([STUCK])} onSubmit={onSubmit} />);

    await user.tab();
    expect(screen.getByRole("button", { name: /Restart/ })).toHaveFocus();
    await user.tab();
    await user.keyboard("{Enter}");

    expect(onSubmit).toHaveBeenCalledWith("1. What should I do with the stuck run?\nAnswer: Skip");
    // The pressed option unmounted; focus stays on the card, not the page.
    expect(document.activeElement).toHaveClass("lg-primitive-qa-list");
  });
});

describe("an Other answer", () => {
  const WITH_OTHER: QAItem = { ...STUCK, allow_other: true };

  it("sends typed text on Enter or Send, in place of an option", async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<QAPrimitive part={card([WITH_OTHER])} onSubmit={onSubmit} />);
    const other = screen.getByLabelText(`Other answer: ${STUCK.question}`);
    const sendButton = screen.getByRole("button", { name: "Send answer" });
    expect(sendButton).toBeDisabled();

    fireEvent.change(other, { target: { value: "Ping the owner first" } });
    expect(sendButton).toBeEnabled();
    await act(async () => {
      fireEvent.keyDown(other, { key: "Enter" });
    });

    expect(onSubmit).toHaveBeenCalledWith("1. What should I do with the stuck run?\nAnswer: Ping the owner first");
  });

  it("keeps the typed text when the send fails", async () => {
    const onSubmit = jest.fn().mockRejectedValue(new Error("Network down"));
    render(<QAPrimitive part={card([WITH_OTHER])} onSubmit={onSubmit} />);
    const other = screen.getByLabelText(`Other answer: ${STUCK.question}`);

    fireEvent.change(other, { target: { value: "Ping the owner first" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Send answer" }));
    });

    expect(useToastStore.getState().toasts[0].message).toBe("Network down");
    expect(screen.getByLabelText(`Other answer: ${STUCK.question}`)).toHaveValue("Ping the owner first");
  });
});

describe("several questions on one card", () => {
  const WHEN: QAItem = { id: "when", question: "When?", options: [{ label: "Now" }, { label: "Tonight" }] };

  it("selects with a press and sends every answer together", async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<QAPrimitive part={card([STUCK, WHEN])} onSubmit={onSubmit} />);
    const send = screen.getByRole("button", { name: "Send 2 answers" });

    fireEvent.click(screen.getByRole("button", { name: /Restart/ }));
    expect(screen.getByRole("button", { name: /Restart/ })).toHaveAttribute("aria-pressed", "true");
    expect(onSubmit).not.toHaveBeenCalled();
    expect(send).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Tonight" }));
    await act(async () => {
      fireEvent.click(send);
    });

    expect(onSubmit).toHaveBeenCalledWith(`${ANSWER_RESTART}\n\n2. When?\nAnswer: Tonight`);
  });
});

describe("the thread", () => {
  it("tags a card's answer with the message the card came in", async () => {
    const onPrimitiveSubmit = jest.fn().mockResolvedValue(undefined);
    const messages: ChatMessageView[] = [
      { id: "u1", role: "user", content: "Why is 812 stuck?" },
      { id: "a1", role: "assistant", content: "", parts: [card([STUCK])] },
    ];
    render(<StudioChatMessages messages={messages} onPrimitiveSubmit={onPrimitiveSubmit} />);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Restart/ }));
    });

    expect(onPrimitiveSubmit).toHaveBeenCalledWith(ANSWER_RESTART, { answersQuestion: "a1" });
  });

  it("says an answer sent mid-turn is queued until the turn ends", () => {
    const messages: ChatMessageView[] = [
      { id: "a1", role: "assistant", content: "", parts: [card([STUCK])] },
      { id: "u1", role: "user", content: ANSWER_RESTART, queued: true },
    ];
    render(<StudioChatMessages messages={messages} assistantLabel="Baxter" />);

    expect(screen.getByText("Queued: sends when Baxter finishes this turn")).toHaveAttribute("role", "status");
  });
});

describe("sendCardAnswer", () => {
  const agent = { agentName: "Baxter" };

  it("sends the answer naming the question it answers", async () => {
    const send = jest.fn().mockResolvedValue({});
    await sendCardAnswer({ isBusy: false, loadError: false, send }, "Restart", "a1", agent);

    expect(send).toHaveBeenCalledWith("Restart", { autoApprove: false, answersQuestion: "a1" });
  });

  it("refuses rather than dropping the answer while the agent is working", async () => {
    const send = jest.fn();
    await expect(sendCardAnswer({ isBusy: true, loadError: false, send }, "Restart", "a1", agent)).rejects.toThrow(
      "Baxter is still working on this conversation",
    );
    await expect(
      sendCardAnswer({ isBusy: false, loadError: false, send }, "Restart", "a1", { ...agent, blocked: "Pick a workspace first." }),
    ).rejects.toThrow("Pick a workspace first.");
    await expect(sendCardAnswer(null, "Restart", "a1", agent)).rejects.toThrow("could not be loaded");
    expect(send).not.toHaveBeenCalled();
  });

  it("queues the answer on a thread whose server keeps a message for the running turn", async () => {
    const send = jest.fn().mockResolvedValue({});
    await sendCardAnswer({ isBusy: true, loadError: false, send, queuesWhileBusy: true }, "Restart", "a1", agent);

    expect(send).toHaveBeenCalledWith("Restart", { autoApprove: false, answersQuestion: "a1", queueIfBusy: true });
  });
});
