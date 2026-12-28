import type { PrimitiveSubmit, ThreadPrimitiveSubmit } from "./types";

/**
 * What a card in a settled message sends when it submits.
 *
 * Only a `qa` card is answering a question, so only its reply names the
 * message it came in (`answersQuestion`): the server refuses a second answer to
 * the same question by that id (`chat_question_answer.py`), and refuses any
 * message that holds no question. Every other card — a PR cycle's Repair, a
 * plan's Run, an edit — sends an ordinary message. Tagging those too made the
 * server refuse them as answers to a card that never asked anything.
 */
export function replyFor(
  send: ThreadPrimitiveSubmit | undefined,
  messageId: string,
): (part: { primitive: string }) => PrimitiveSubmit | undefined {
  if (!send) return () => undefined;
  return (part) =>
    part.primitive === "qa"
      ? (content) => send(content, { answersQuestion: messageId })
      : (content) => send(content);
}
