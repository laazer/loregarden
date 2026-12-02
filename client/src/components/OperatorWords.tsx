import { Textarea } from "./ui/Textarea";
import "./OperatorWords.css";

/**
 * The operator's own words, sent with the option they picked rather than in
 * place of it. On blob-sprite-studio-190 "Reject — regenerate canonical (say
 * what is wrong)" could only be sent bare, because picking an option cleared
 * the typed answer; the agent guessed what was wrong, and guessed wrong.
 */
export function OperatorWords({
  value,
  onChange,
  required,
  sentWithChoice,
}: {
  value: string;
  onChange: (value: string) => void;
  /** The picked option needs words to mean anything. */
  required: boolean;
  /** False for an agent's CLI question, where the words replace the pick. */
  sentWithChoice: boolean;
}) {
  const label = required
    ? "Say what — this choice needs your words"
    : sentWithChoice
      ? "Add your own words (optional, sent with your choice)"
      : "Optional freeform reply (instead of structured answers)";
  return (
    <label className="operator-words">
      <span className={required ? "operator-words-label operator-words-label--required" : "operator-words-label"}>
        {label}
      </span>
      <Textarea
        className="operator-words-input"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        rows={3}
        required={required}
        aria-required={required}
      />
    </label>
  );
}
