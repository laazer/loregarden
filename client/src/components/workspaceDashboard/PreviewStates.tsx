/**
 * The Preview section's states that show no frame (design e07357d5, D7–D10).
 *
 * Not set up and Not running are the common answers, so they are drawn as
 * next steps in the section's empty style; only Config error is an alert.
 */

import { useEffect, useRef, useState } from "react";

import { copyText } from "../../lib/clipboard";
import { platform } from "../../services/platform";
import { describeError, pushToast } from "../../state/toastStore";
import { Button } from "../ui/Button";
import type { CheckAgain } from "./useCheckAgain";

/** Parses as-is when pasted: Vite's default port, not a `<port>` placeholder. */
const SNIPPET = "url: http://localhost:5173";
const COPIED_MS = 2_000;

export function CheckAgainButton({ check }: { check: CheckAgain }) {
  return (
    <Button variant="secondary" compact disabled={check.checking} aria-busy={check.checking} onClick={check.run}>
      {check.checking ? "Checking…" : "Check again"}
    </Button>
  );
}

export function NotSetUp({ workspaceSlug }: { workspaceSlug: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );

  const copy = async () => {
    try {
      await copyText(SNIPPET);
    } catch (error) {
      pushToast({ tone: "error", title: "Could not copy the snippet", message: describeError(error, "Clipboard unavailable") });
      return;
    }
    setCopied(true);
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), COPIED_MS);
  };

  return (
    <div className="wsd-section-empty">
      <p className="wsd-preview-lead">
        No preview is set up for {workspaceSlug}. Add <code>.loregarden/preview.yaml</code> to the repository with
        the address its dev server listens on:
      </p>
      <div className="wsd-preview-snippet">
        <pre>
          <code>{SNIPPET}</code>
        </pre>
        <Button variant="secondary" compact aria-label="Copy preview.yaml snippet" onClick={() => void copy()}>
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
    </div>
  );
}

export function NotRunning({ url, check }: { url: string | null; check: CheckAgain }) {
  return (
    <div className="wsd-section-empty">
      <p className="wsd-preview-lead">
        Nothing is answering at {url ?? "the configured address"}. Start the workspace&rsquo;s dev server (for
        example <code>task dev</code>); the preview appears here within 5 seconds of it starting.
      </p>
      <CheckAgainButton check={check} />
    </div>
  );
}

export function ConfigError({
  configPath,
  error,
  check,
}: {
  configPath: string;
  error: string | null;
  check: CheckAgain;
}) {
  return (
    <div className="wsd-section-error" role="alert">
      <p>
        {configPath} cannot be used: {error ?? "the file could not be read"}
      </p>
      <p>Fix the file and choose Check again; it is also re-read every 5 seconds.</p>
      <CheckAgainButton check={check} />
    </div>
  );
}

/** Same words as the web_embed primitive's refusal. */
export function AppItselfNotice({ src }: { src: string }) {
  return (
    <div className="wsd-section-empty">
      <p className="wsd-preview-lead">This is Loregarden itself, which cannot run inside its own sandboxed embed.</p>
      <code className="wsd-preview-url">{src}</code>
      <p className="wsd-preview-lead">
        <Button variant="secondary" compact onClick={() => void platform.openExternal(src)}>
          Open outside
        </Button>
      </p>
    </div>
  );
}
