import { useId } from "react";

import { isChoice, type QAItem } from "./types";
import { Button } from "../../ui/Button";
import { Input } from "../../ui/Input";
import { Textarea } from "../../ui/Textarea";

import "./QAPrimitive.css";

/**
 * One question while it can still be answered.
 *
 * A free-text question is a text box. A choice is its options as buttons, plus
 * a text box when `allow_other` is set. With `onPick`, a press answers at once
 * (the card's only question); without it, a press selects, shown by
 * `aria-pressed`, and the card's Send button sends every answer together.
 */
export function QAItemField({
  item,
  index,
  answer,
  disabled,
  onChange,
  onPick,
  onSubmitOther,
}: {
  item: QAItem;
  index: number;
  answer: string;
  /** True while the card's answer is being sent. */
  disabled: boolean;
  onChange: (value: string) => void;
  /** Answer with this option now, rather than selecting it. */
  onPick?: (label: string) => void;
  /** Enter in the "Other" box sends, for a card that answers at once. */
  onSubmitOther?: () => void;
}) {
  const questionId = useId();
  const choice = isChoice(item);
  const options = item.options ?? [];

  if (!choice) {
    return (
      <label className="lg-primitive-qa-item">
        <span className="lg-primitive-qa-question">
          <span>{index + 1}</span>
          {item.question}
        </span>
        <Textarea
          value={answer}
          rows={2}
          placeholder="Your answer…"
          aria-label={item.question}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
        />
      </label>
    );
  }

  // The typed answer is whatever is held that is not one of the options.
  const otherText = options.some((option) => option.label === answer) ? "" : answer;
  return (
    <div className="lg-primitive-qa-item">
      <span className="lg-primitive-qa-question" id={questionId}>
        {/* The badge is the card's numbering, not part of the group's name. */}
        <span aria-hidden>{index + 1}</span>
        {item.question}
      </span>
      <div className="lg-primitive-qa-options" role="group" aria-labelledby={questionId}>
        {options.map((option) => (
          <Button
            key={option.label}
            variant="plain"
            className="lg-primitive-qa-option"
            disabled={disabled}
            aria-pressed={onPick ? undefined : answer === option.label}
            onClick={() => (onPick ? onPick(option.label) : onChange(option.label))}
          >
            <span className="lg-primitive-qa-option-label">{option.label}</span>
            {option.description ? (
              <span className="lg-primitive-qa-option-description">{option.description}</span>
            ) : null}
          </Button>
        ))}
      </div>
      {item.allow_other ? (
        <Input
          className="lg-primitive-qa-other"
          value={otherText}
          placeholder="Something else…"
          aria-label={`Other answer: ${item.question}`}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && onSubmitOther && otherText.trim()) {
              event.preventDefault();
              onSubmitOther();
            }
          }}
        />
      ) : null}
    </div>
  );
}
