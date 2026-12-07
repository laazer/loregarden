import type { RuntimeOption, RuntimeOptions } from "../api/client";

const DEFAULT_CODEX_OPTION: RuntimeOption = { id: "", label: "Default (Codex profile)" };

export interface CodexModelChoices {
  /** What the Codex model Select offers, always including the saved pin. */
  options: RuntimeOption[];
  /** Set when the saved pin is not one the signed-in Codex account can run. */
  warning: string | null;
}

/**
 * The Codex model picker's options for a saved pin.
 *
 * The picker used to offer only the models Codex lists. A pin Codex had since
 * stopped serving (blobert's gpt-5.5) then had no option, so the Select showed
 * "Default" while every Codex run failed on the pinned model. A saved pin is
 * now always shown as itself: a model Codex runs but hides from its own picker
 * by its name, and one it no longer serves flagged as unavailable. The server
 * refuses to save the second, so the warning says that too.
 *
 * While the catalogue is still probing, or could not be read, nothing is known
 * about the pin, so it is shown plainly and not flagged.
 */
export function codexModelChoices(
  options: RuntimeOptions,
  savedModel: string,
): CodexModelChoices {
  const listed = options.codex_models ?? [DEFAULT_CODEX_OPTION];
  const pin = savedModel.trim();
  if (!pin || listed.some((opt) => opt.id === pin)) {
    return { options: listed, warning: null };
  }
  const unlisted = (options.codex_unlisted_models ?? []).find((opt) => opt.id === pin);
  if (unlisted) {
    return {
      options: [...listed, { id: pin, label: `${unlisted.label} (hidden in Codex's own picker)` }],
      warning: null,
    };
  }
  const status = options.model_discovery?.codex?.status;
  if (status !== "fresh" && status !== "stale") {
    return { options: [...listed, { id: pin, label: pin }], warning: null };
  }
  return {
    options: [...listed, { id: pin, label: `${pin} (not available to this Codex account)` }],
    warning:
      `${pin} is not available to the signed-in Codex account, so Codex runs fail ` +
      "and this setting cannot be saved as it is. Pick another model, or the profile default.",
  };
}
