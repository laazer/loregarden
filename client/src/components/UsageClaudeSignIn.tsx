import { useClaudeLogin } from "../hooks/useClaudeLogin";
import { ClaudeLoginWaiting } from "./ClaudeLoginWaiting";
import { LoadFailed } from "./garden/GardenState";
import { Button } from "./ui/Button";

/**
 * Sign Claude in from the Usage modal, shown while the server
 * says a sign-in would bring its limits back. It goes away with that flag: a
 * finished login re-reads usage.
 */
export function UsageClaudeSignIn({ refreshing }: { refreshing: boolean }) {
  const { login, phase, start, submit, cancel, busy } = useClaudeLogin();

  if (login.isError && !login.data) {
    return (
      <div className="usage-sign-in">
        <LoadFailed line what="The Claude login" error={login.error} onRetry={login.refetch} />
      </div>
    );
  }
  const session = login.data?.session;
  const problem = phase === "failed" ? session?.error : login.data?.status?.error;
  return (
    <div className="usage-sign-in" aria-live="polite">
      {phase === "waiting" && session ? (
        <>
          <ClaudeLoginWaiting session={session} submit={submit} busy={busy} />
          <Button variant="secondary" disabled={busy} onClick={() => cancel.mutate()}>
            {cancel.isPending ? "Cancelling…" : "Cancel sign-in"}
          </Button>
        </>
      ) : phase === "succeeded" && refreshing ? (
        <p className="modal-hint">Signed in. Reading your limits…</p>
      ) : (
        <>
          {problem ? (
            <p className="usage-sign-in-problem" role="alert">
              {problem}
            </p>
          ) : null}
          <Button variant="primary" disabled={busy || login.isPending} onClick={() => start.mutate()}>
            {start.isPending ? "Opening browser…" : "Sign in to Claude"}
          </Button>
        </>
      )}
    </div>
  );
}
