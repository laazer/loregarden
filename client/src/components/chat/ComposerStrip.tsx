import type { ComposerCommandsBinding } from "../../hooks/useComposerCommands";
import { Button } from "../ui/Button";
import "./ComposerCommands.css";

/**
 * The strip above the composer: the `/help` list, and the messages `/queue` is
 * holding.
 *
 * Queued messages sit here because they are typed and not yet sent, because
 * the conversation is busy. Putting them in the transcript would claim they
 * were said; putting them in a drawer would hide that they exist.
 */
export function ComposerStrip({ commands }: { commands: ComposerCommandsBinding }) {
  const { queued, helpCommands } = commands;
  if (!queued.length && !helpCommands) return null;

  return (
    <div className="lg-composer-strip" role="group" aria-label="Help and queued messages">
      {helpCommands ? (
        <div className="lg-composer-help" role="region" aria-label="Composer commands">
          <div className="lg-composer-help-header">
            <span className="lg-composer-queued-label">Commands</span>
            <Button
              variant="plain"
              className="lg-composer-strip-btn lg-composer-strip-btn--quiet"
              aria-label="Dismiss help"
              onClick={commands.closeHelp}
            >
              ×
            </Button>
          </div>
          <ul
            className="lg-composer-help-list scroll-focus-ring"
            aria-label="Composer slash commands"
            tabIndex={0}
          >
            {helpCommands.map((command) => (
              <li key={command.name}>
                <code>/{command.name}</code>
                {command.aliases.length ? (
                  <span className="lg-composer-help-aliases">
                    {" "}
                    ({command.aliases.map((alias) => `/${alias}`).join(", ")})
                  </span>
                ) : null}
                <span className="lg-composer-help-summary"> — {command.summary}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {queued.map((entry) => (
        <div key={entry.id} className="lg-composer-queued" title="Sends as soon as the reply lands">
          <span className="lg-composer-queued-label">Queued</span>
          <span className="lg-composer-queued-body">{entry.content}</span>
          <Button
            variant="plain"
            className="lg-composer-strip-btn"
            onClick={() => commands.cancelQueued(entry.id)}
          >
            Cancel
          </Button>
        </div>
      ))}
    </div>
  );
}
