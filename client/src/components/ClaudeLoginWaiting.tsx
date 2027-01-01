import { useId, useState } from "react";

import type { ClaudeLoginSession } from "../api/claudeLoginApi";
import type { ClaudeLogin } from "../hooks/useClaudeLogin";
import { Button } from "./ui/Button";
import { Input } from "./ui/Input";

/** A login waiting on the browser, with the code field for when the browser did not open. */
export function ClaudeLoginWaiting({
  session,
  submit,
  busy,
}: {
  session: ClaudeLoginSession;
  submit: ClaudeLogin["submit"];
  busy: boolean;
}) {
  const codeFieldId = useId();
  const [code, setCode] = useState("");
  return (
    <>
      <p className="modal-hint" style={{ margin: 0 }}>
        Waiting for you to sign in on claude.ai in your browser (Google sign-in works there). This
        updates on its own when you finish.
      </p>
      <form
        style={{ display: "grid", gap: 8 }}
        onSubmit={(e) => {
          e.preventDefault();
          if (code.trim()) submit.mutate(code.trim());
        }}
      >
        {session.manual_url && (
          <p className="modal-hint" style={{ margin: 0 }}>
            Browser didn&apos;t open?{" "}
            <a href={session.manual_url} target="_blank" rel="noreferrer">
              Open the sign-in page
            </a>
            , then paste the code it shows.
          </p>
        )}
        <label className="field-label" htmlFor={codeFieldId}>
          Sign-in code (only if the page shows one)
        </label>
        <div style={{ display: "flex", gap: 8 }}>
          <Input
            id={codeFieldId}
            className="input"
            style={{ flex: 1 }}
            value={code}
            autoComplete="off"
            spellCheck={false}
            disabled={busy}
            onChange={(e) => setCode(e.target.value)}
          />
          <Button type="submit" variant="secondary" disabled={busy || !code.trim()}>
            {submit.isPending ? "Sending…" : "Submit code"}
          </Button>
        </div>
        {session.code_submitted && (
          <p className="modal-hint" style={{ margin: 0 }}>
            Code sent — finishing the login…
          </p>
        )}
      </form>
    </>
  );
}
