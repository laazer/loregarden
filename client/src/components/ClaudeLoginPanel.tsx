import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { claudeLoginApi, type ClaudeLoginResponse } from "../api/claudeLoginApi";
import { describeError, pushToast } from "../state/toastStore";
import { Button } from "./ui/Button";
import { Input } from "./ui/Input";

const QUERY_KEY = ["claude-login"];
const WAITING_POLL_MS = 2000;

/**
 * Log Claude Code in while the server runs: the login `task dev` offers at start
 * is otherwise gone once skipped. The server runs `claude auth login`, which
 * opens claude.ai in the browser (Google sign-in is offered there).
 */
export function ClaudeLoginPanel({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const codeFieldId = useId();
  const [code, setCode] = useState("");

  const login = useQuery({
    queryKey: QUERY_KEY,
    queryFn: () => claudeLoginApi.read(),
    refetchInterval: (query) =>
      query.state.data?.session.phase === "waiting" ? WAITING_POLL_MS : false,
  });
  const store = (data: ClaudeLoginResponse) => qc.setQueryData(QUERY_KEY, data);

  const start = useMutation({
    meta: { errorTitle: "Log in to Claude" },
    mutationFn: () => claudeLoginApi.start(),
    onSuccess: (data) => {
      setCode("");
      store(data);
    },
  });
  const submit = useMutation({
    meta: { errorTitle: "Submit Claude login code" },
    mutationFn: (value: string) => claudeLoginApi.submitCode(value),
    onSuccess: store,
  });
  const cancel = useMutation({
    meta: { errorTitle: "Cancel Claude login" },
    mutationFn: () => claudeLoginApi.cancel(),
    onSuccess: store,
  });

  const phase = login.data?.session.phase;
  // Announce a login that finished here, and let the usage meters read it.
  const previousPhase = useRef(phase);
  useEffect(() => {
    if (previousPhase.current === "waiting" && phase === "succeeded") {
      pushToast({ tone: "success", title: "Claude", message: "Claude Code is logged in." });
      void qc.invalidateQueries({ queryKey: ["usage"] });
    }
    previousPhase.current = phase;
  }, [phase, qc]);

  const busy = start.isPending || submit.isPending || cancel.isPending;

  return (
    <>
      <div className="modal-body" style={{ display: "grid", gap: 12 }} aria-live="polite">
        <LoginBody
          data={login.data}
          loading={login.isPending}
          loadError={login.isError ? describeError(login.error, "request failed") : null}
        />

        {phase === "waiting" && login.data && (
          <form
            style={{ display: "grid", gap: 8 }}
            onSubmit={(e) => {
              e.preventDefault();
              if (code.trim()) submit.mutate(code.trim());
            }}
          >
            {login.data.session.manual_url && (
              <p className="modal-hint" style={{ margin: 0 }}>
                Browser didn&apos;t open?{" "}
                <a href={login.data.session.manual_url} target="_blank" rel="noreferrer">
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
            {login.data.session.code_submitted && (
              <p className="modal-hint" style={{ margin: 0 }}>
                Code sent — finishing the login…
              </p>
            )}
          </form>
        )}
      </div>

      <div className="modal-footer">
        <Button variant="secondary" disabled={busy || login.isFetching} onClick={() => void login.refetch()}>
          {login.isFetching && !login.isPending ? "Checking…" : "Refresh"}
        </Button>
        <div style={{ flex: 1 }} />
        <Button variant="secondary" disabled={busy} onClick={onClose}>
          Close
        </Button>
        {phase === "waiting" ? (
          <Button variant="primary" disabled={busy} onClick={() => cancel.mutate()}>
            {cancel.isPending ? "Cancelling…" : "Cancel login"}
          </Button>
        ) : (
          <Button
            variant="primary"
            disabled={busy || login.isPending}
            onClick={() => start.mutate()}
          >
            {start.isPending
              ? "Starting…"
              : login.data?.status?.logged_in
                ? "Log in again"
                : "Log in with Claude"}
          </Button>
        )}
      </div>
    </>
  );
}

function LoginBody({
  data,
  loading,
  loadError,
}: {
  data: ClaudeLoginResponse | undefined;
  loading: boolean;
  loadError: string | null;
}) {
  if (loading) return <p className="modal-hint">Checking Claude login…</p>;
  if (loadError || !data) {
    return (
      <p className="modal-hint" role="alert" style={{ color: "var(--red)" }}>
        Could not check the Claude login: {loadError ?? "no response"}
      </p>
    );
  }
  const { status, session } = data;
  if (session.phase === "waiting") {
    return (
      <p className="modal-hint" style={{ margin: 0 }}>
        Waiting for you to sign in on claude.ai in your browser (Google sign-in works there). This
        updates on its own when you finish.
      </p>
    );
  }
  return (
    <>
      {session.phase === "failed" && session.error && (
        <p className="modal-hint" role="alert" style={{ margin: 0, color: "var(--red)" }}>
          Login failed: {session.error}
        </p>
      )}
      {session.phase === "cancelled" && (
        <p className="modal-hint" style={{ margin: 0 }}>
          Login cancelled.
        </p>
      )}
      {status?.error ? (
        <p className="modal-hint" role="alert" style={{ margin: 0, color: "var(--red)" }}>
          {status.error}
        </p>
      ) : status?.logged_in ? (
        <p className="modal-hint" style={{ margin: 0 }}>
          Claude Code is logged in{status.auth_method ? ` (${status.auth_method})` : ""}. Usage meters
          read this login.
        </p>
      ) : (
        <p className="modal-hint" style={{ margin: 0 }}>
          Claude Code is logged out, so the Usage modal cannot show live Claude limits. Log in to
          open claude.ai in your browser, where you can sign in with Google.
        </p>
      )}
    </>
  );
}
