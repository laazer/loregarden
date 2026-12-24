import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId } from "react";

import { canaryApi, canaryKeys, type NightlyCanarySetting } from "../api/canaryApi";
import { canaryStartTime } from "../lib/canaryStatus";
import { formatLocalTimestamp } from "../lib/timestamps";
import { describeError } from "../state/toastStore";
import { Button } from "./ui/Button";
import { Input } from "./ui/Input";

/** The answer to "are nightly canaries running?", in one sentence. */
function runningSentence(setting: NightlyCanarySetting, enabled: boolean): string {
  if (setting.sandbox) {
    return `The switch is ${enabled ? "on" : "off"}, but this is a sandbox server: it never starts a canary.`;
  }
  return enabled
    ? `On: each night at ${canaryStartTime(setting.utc_hour)} every workspace gets a canary, unless its profile turns it off.`
    : "Off: no workspace gets a nightly canary.";
}

function sourceSentence(setting: NightlyCanarySetting): string {
  if (setting.source === "stored" && setting.updated_at) {
    return `Set here ${formatLocalTimestamp(setting.updated_at)}. The server's environment says ${setting.server_default ? "on" : "off"}, which no longer decides.`;
  }
  return `Not set here yet: the server's environment (LOREGARDEN_NIGHTLY_CANARY_ENABLED) says ${setting.server_default ? "on" : "off"}.`;
}

/**
 * Turn the nightly workspace canaries on or off for every workspace, at runtime.
 *
 * The Canaries tab of Settings: it draws the dialog's body and footer, and the
 * Settings modal owns the shell, the heading and the tab bar. The switch saves
 * as it is flipped; the next reconciliation pass obeys it. A workspace's own
 * profile (`canary.enabled`) can still turn its canary off.
 */
export function CanarySettingsPanel({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const toggleId = useId();
  const statusId = useId();

  const setting = useQuery({
    queryKey: canaryKeys.setting,
    queryFn: () => canaryApi.setting(),
    meta: { errorTitle: "Load canary setting" },
  });
  const save = useMutation({
    // Drawn beside the switch too; the toast still reports a save that fails
    // after the dialog has closed.
    meta: { errorTitle: "Save canary setting" },
    mutationFn: (next: boolean) => canaryApi.saveSetting(next),
    onSuccess: (next) => {
      qc.setQueryData(canaryKeys.setting, next);
      // Each workspace's history names the switch that keeps its canary off.
      void qc.invalidateQueries({ queryKey: canaryKeys.all });
    },
  });

  const saved = setting.data;
  // While a save is in flight the switch shows where it is going.
  const enabled = save.isPending && save.variables !== undefined ? save.variables : saved?.enabled;

  return (
    <>
      <div className="modal-body" style={{ display: "grid", gap: 12 }}>
        {setting.isPending ? (
          <p className="modal-hint">Loading the canary switch…</p>
        ) : setting.isError || !saved ? (
          <div style={{ display: "grid", gap: 8, justifyItems: "start" }}>
            <p className="modal-hint" role="alert" style={{ color: "var(--red)", margin: 0 }}>
              Could not load the canary switch: {describeError(setting.error, "request failed")}
            </p>
            <Button variant="secondary" onClick={() => void setting.refetch()}>
              Try again
            </Button>
          </div>
        ) : (
          <div className="state-card">
            <div className="state-label">Nightly canaries</div>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 4 }}>
              <Input
                id={toggleId}
                type="checkbox"
                role="switch"
                checked={Boolean(enabled)}
                aria-describedby={statusId}
                aria-busy={save.isPending}
                // Not disabled while saving: that would drop keyboard focus.
                onChange={(e) => {
                  if (save.isPending) return;
                  save.mutate(e.target.checked);
                }}
              />
              <label htmlFor={toggleId}>Run nightly canaries for every workspace</label>
            </div>
            <div id={statusId} aria-live="polite">
              <p className="modal-hint" style={{ marginTop: 6 }}>
                {save.isPending ? "Saving…" : runningSentence(saved, Boolean(enabled))}
              </p>
              {!save.isPending && (
                <p className="modal-hint" style={{ marginTop: 4 }}>
                  {sourceSentence(saved)}
                </p>
              )}
            </div>
            {save.isError && (
              <p className="modal-hint" role="alert" style={{ marginTop: 4, color: "var(--red)" }}>
                Could not save the canary switch, so it is still {saved.enabled ? "on" : "off"}:{" "}
                {describeError(save.error, "request failed")}
              </p>
            )}
          </div>
        )}
      </div>

      <div className="modal-footer">
        <Button variant="secondary" onClick={onClose}>
          Close
        </Button>
      </div>
    </>
  );
}
