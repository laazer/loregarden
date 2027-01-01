import type { ClaudeLoginResponse } from "../api/claudeLoginApi";
import { useClaudeLogin } from "../hooks/useClaudeLogin";
import { ClaudeLoginWaiting } from "./ClaudeLoginWaiting";
import { LoadFailed } from "./garden/GardenState";
import { Button } from "./ui/Button";

/**
 * Log Claude Code in while the server runs: the login `task dev` offers at start
 * is otherwise gone once skipped. The server runs `claude auth login`, which
 * opens claude.ai in the browser (Google sign-in is offered there).
 */
export function ClaudeLoginPanel({ onClose }: { onClose: () => void }) {
  const { login, phase, start, submit, cancel, busy } = useClaudeLogin();

  return (
    <>
      <div className="modal-body" style={{ display: "grid", gap: 12 }} aria-live="polite">
        {phase === "waiting" && login.data ? (
          <ClaudeLoginWaiting session={login.data.session} submit={submit} busy={busy} />
        ) : (
          <LoginBody
            data={login.data}
            loading={login.isPending}
            loadError={login.error}
            onRetry={login.refetch}
          />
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
  onRetry,
}: {
  data: ClaudeLoginResponse | undefined;
  loading: boolean;
  loadError: unknown;
  onRetry: () => Promise<unknown>;
}) {
  if (loading) return <p className="modal-hint">Checking Claude login…</p>;
  if (loadError || !data) {
    return (
      <LoadFailed line what="The Claude login" error={loadError} onRetry={onRetry} />
    );
  }
  const { status, session } = data;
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
