import { useEffect, useRef, useState } from "react";

import { PrimitiveCard } from "./PrimitiveCard";
import { QAItemField } from "./QAItemField";
import { isChoice, type LaterUserReply, type PrimitiveSubmit, type QAItem, type QAPart } from "./types";
import { toastActionFailed } from "../../../state/toastStore";
import { Button } from "../../ui/Button";

function initialAnswers(items: QAItem[]): string[] {
  return items.map((item) => item.answer ?? "");
}

export function QAPrimitive({
  part,
  onSubmit,
  laterUserReply,
}: {
  part: QAPart;
  /** Rejects when the answer did not go; the card then keeps its options. */
  onSubmit?: PrimitiveSubmit;
  /**
   * The first user message after this card's, supplied by the thread.
   *
   * The card cannot see the message after its own, so it is given the fact
   * rather than inferring one from `part`. Absent or null is the card exactly as
   * it has always been.
   */
  laterUserReply?: LaterUserReply | null;
}) {
  const items = part.items ?? [];
  const signature = JSON.stringify(items);
  // Keyed on the questions themselves: a re-render of the surrounding thread
  // must not wipe answers the user has typed but not yet sent.
  const [state, setState] = useState(() => ({
    signature,
    answers: initialAnswers(items),
    submitted: false,
    sending: false,
  }));
  if (state.signature !== signature) {
    setState({ signature, answers: initialAnswers(items), submitted: false, sending: false });
  }
  const { answers, submitted, sending } = state;
  // Held synchronously: two presses in one frame both see `sending` false, and
  // the second would send the answer twice.
  const inFlight = useRef(false);
  const listRef = useRef<HTMLDivElement>(null);
  // The pressed option unmounts once the answer is sent; focus lands on the
  // answers it left behind rather than falling to the page.
  useEffect(() => {
    if (submitted && (!document.activeElement || document.activeElement === document.body)) {
      listRef.current?.focus();
    }
  }, [submitted]);
  const setAnswers = (next: (current: string[]) => string[]) =>
    setState((current) => ({ ...current, answers: next(current.answers) }));
  // Text the operator typed and has not sent. Compared against what
  // `initialAnswers` seeded the state with, not against "": a card that arrived
  // carrying stored answers is not a draft, and comparing against "" would pin
  // every such card open forever.
  const draft = answers.some((answer, index) => answer !== (items[index]?.answer ?? ""));
  // The third reason a card is read-only, beside `part.interactive` and a submit
  // made here: the operator already answered in prose, which is the rule
  // `living_map/records.py` settles the Living Map on. A card the Map records as
  // settled must not still be asking.
  //
  // Zero items keeps its own branch — "Answered" over a card that never asked
  // anything is a new lie — and a draft wins, because the flip must never
  // discard text the operator typed.
  const answeredInThread = items.length > 0 && Boolean(laterUserReply) && !submitted && !draft;
  // A card with no questions is unanswerable, so it must not present itself as
  // something to answer: it used to render "Answer these before continuing"
  // over a Send button that could never enable, with nothing to type into.
  // The server now rejects an empty `items` at parse time; this covers the rows
  // stored before it did.
  const canAnswer =
    items.length > 0 &&
    part.interactive !== false &&
    Boolean(onSubmit) &&
    !submitted &&
    !answeredInThread;
  const complete = items.length > 0 && items.every((_, index) => answers[index]?.trim());
  // The card's only question, as a choice: a press is the answer, not a selection.
  const answersOnPress = items.length === 1 && isChoice(items[0]);
  // Typing needs a Send button; a press-to-answer card without "Other" has none.
  const showsSend = !answersOnPress || Boolean(items[0]?.allow_other);

  // `fromPress`: the answer was one option press, so a failure can drop it and
  // lose nothing. That matters for a 409 — answered in another tab — where a
  // held answer would count as a draft and keep the card asking.
  const send = async (final: string[], fromPress = false) => {
    if (!onSubmit || inFlight.current) return;
    if (!items.every((_, index) => final[index]?.trim())) return;
    const content = items
      .map((item, index) => `${index + 1}. ${item.question}\nAnswer: ${final[index].trim()}`)
      .join("\n\n");
    inFlight.current = true;
    try {
      const pending = onSubmit(content);
      // A host that returns nothing has sent it already; only a promise is in flight.
      if (pending !== undefined) {
        setState((current) => ({ ...current, answers: final, sending: true }));
        await pending;
      }
      setState((current) => ({ ...current, answers: final, sending: false, submitted: true }));
    } catch (error) {
      // Same title as the send mutation's own toast, so one failure is one toast.
      toastActionFailed("Send message", error);
      setState((current) => ({
        ...current,
        sending: false,
        answers: fromPress ? initialAnswers(items) : current.answers,
      }));
    } finally {
      inFlight.current = false;
    }
  };
  const submit = () => void send(answers);
  const setAnswer = (index: number, value: string) =>
    setAnswers((current) => {
      const next = [...current];
      next[index] = value;
      return next;
    });

  return (
    <PrimitiveCard
      kind="qa"
      tint={canAnswer ? "you" : "mute"}
      // The only card with a coloured edge: it is waiting on you.
      className={canAnswer ? "lg-primitive-card--needs-you" : undefined}
      title={part.title ?? "Questions & answers"}
      // The chip says sent, waiting or empty; the line under the title is the ask.
      subtitle={
        submitted ? null : canAnswer ? part.prompt ?? "Answer these before continuing" : items.length ? "Question and answer review" : null
      }
      status={
        sending
          ? { tone: "wait", label: "Sending…" }
          : submitted
          ? { tone: "done", label: "Answers sent" }
          : answeredInThread
            // Where the answer came from, which is what distinguishes it from
            // "Answers sent" — a submit made through this card in this session.
            ? { tone: "done", label: "Answered in the thread" }
            : canAnswer
              ? { tone: "you", label: items.length === 1 ? "Needs you" : `Needs you · ${items.length}` }
              : items.length
                ? null
                : { tone: "wait", label: "Nothing to answer" }
      }
      footerHint={
        canAnswer ? (answersOnPress ? "Pick one; it goes back into this chat" : "Answers go back into this chat") : null
      }
      actions={
        canAnswer && showsSend ? (
          <Button variant="primary" compact disabled={!complete || sending} onClick={submit}>
            {items.length === 1 ? "Send answer" : `Send ${items.length} answers`}
          </Button>
        ) : null
      }
    >
      <p className="lg-primitive-qa-live" role="status">
        {sending ? "Sending your answer…" : submitted ? "Answer sent." : ""}
      </p>
      {items.length ? (
        <div className="lg-primitive-qa-list" ref={listRef}
          // Focusable only to catch focus from the option that sent the answer
          // and unmounted; -1 is never a tab stop.
          tabIndex={submitted ? -1 : undefined}
          aria-busy={sending || undefined}>
          {items.map((item, index) =>
            canAnswer ? (
              <QAItemField
                key={item.id}
                item={item}
                index={index}
                answer={answers[index] ?? ""}
                disabled={sending}
                onChange={(value) => setAnswer(index, value)}
                onPick={answersOnPress ? (label) => void send([label], true) : undefined}
                onSubmitOther={answersOnPress ? submit : undefined}
              />
            ) : (
            <div key={item.id} className="lg-primitive-qa-item">
              <span className="lg-primitive-qa-question">
                <span>{index + 1}</span>
                {item.question}
              </span>
              {answers[index]?.trim() ? (
                <span className="lg-primitive-qa-answer">{answers[index].trim()}</span>
              ) : answeredInThread ? (
                // The per-item "Not answered" placeholder is the other half of
                // the same lie: one reply is not an answer to question 2
                // specifically, but neither did the operator leave it unanswered.
                // The whole card's answer is the one block below.
                null
              ) : (
                <span className="lg-primitive-qa-answer">Not answered</span>
              )}
            </div>
            ),
          )}
        </div>
      ) : (
        <p className="lg-primitive-card-sub">
          This card carried no questions, so there is nothing to answer — the
          agent emitted a malformed question card. Its reply text is unchanged
          above; reply in the thread to keep going.
        </p>
      )}
      {answeredInThread && laterUserReply ? (
        // One block for the whole card, read after the questions. In full and
        // wrapped: a clamp or a "show more" would be the same lie in a new
        // place, hiding what the operator said.
        <div className="lg-primitive-qa-reply">
          <span className="lg-primitive-qa-reply-label">Your reply</span>
          <p className="lg-primitive-qa-reply-text">
            {laterUserReply.text.trim() || "The reply that followed carried no text."}
          </p>
        </div>
      ) : null}
    </PrimitiveCard>
  );
}
