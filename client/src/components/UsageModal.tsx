import { IconCloseButton } from "./IconCloseButton";

import type { UsageBreakdownItem, UsageMeter, UsageProviderSnapshot, UsageSnapshot } from "../api/client";
import { Button } from "./ui/Button";
import { ModalShell } from "./ui/ModalShell";
import { MutedDash } from "./ui/MutedDash";
import { NothingYet } from "./garden/GardenState";
import { UsageClaudeSignIn } from "./UsageClaudeSignIn";

interface UsageModalProps {
  open: boolean;
  snapshot: UsageSnapshot | undefined;
  isLoading: boolean;
  error: Error | null;
  onClose: () => void;
  onRefresh: () => void;
}

function formatMeterValue(meter: UsageMeter): string {
  if (meter.unit === "percent") {
    return `${meter.used.toFixed(0)}%`;
  }
  if (meter.unit === "dollars") {
    const used = `$${meter.used.toFixed(2)}`;
    return meter.limit != null ? `${used} / $${meter.limit.toFixed(2)}` : used;
  }
  return `${meter.used.toFixed(0)}${meter.limit != null ? ` / ${meter.limit.toFixed(0)}` : ""}`;
}

function meterBarColor(status: UsageMeter["status"]): string {
  if (status === "critical") return "var(--red)";
  if (status === "warning") return "var(--amb)";
  return "var(--grn)";
}

const PROVIDER_TITLES: Record<UsageProviderSnapshot["provider"], string> = {
  claude: "Claude",
  cursor: "Cursor",
  codex: "Codex",
};

function providerTitle(provider: UsageProviderSnapshot["provider"]): string {
  return PROVIDER_TITLES[provider] ?? provider;
}

function breakdownLabel(item: UsageBreakdownItem): string {
  if (item.unit === "tokens") return `${Math.round(item.amount).toLocaleString()} tokens`;
  if (item.unit === "events") return `${Math.round(item.amount).toLocaleString()} events`;
  return `${item.amount.toFixed(1)} ${item.unit}`;
}

function ProviderSection({
  provider,
}: {
  provider: UsageProviderSnapshot;
}) {
  return (
    <section className="usage-provider-section">
      <div className="usage-provider-header">
        <div>
          <div className="state-label">{providerTitle(provider.provider)}</div>
          <h3 className="usage-provider-title">
            {provider.plan ?? (provider.logged_in && !provider.needs_login ? "Signed in" : "Not signed in")}
          </h3>
          <div className="usage-provider-model">
            <span className="usage-provider-model-value">
              {provider.configured_model || "CLI default model"}
            </span>
            {provider.active_adapter && <span className="usage-provider-active">active</span>}
          </div>
        </div>
        {provider.error && <span className="usage-provider-error">{provider.error}</span>}
        {provider.from_cache && provider.cached_at && (
          <span className="usage-provider-cached">
            Cached {new Date(provider.cached_at).toLocaleString()}
          </span>
        )}
        {!provider.from_cache && provider.observed_at && (
          <span className="usage-provider-cached">
            Recorded {new Date(provider.observed_at).toLocaleString()}
          </span>
        )}
      </div>

      {provider.meters.length > 0 ? (
        <div className="usage-meter-list">
          {provider.meters.map((meter) => {
            const percent =
              meter.percent_used ??
              (meter.limit && meter.limit > 0 ? (meter.used / meter.limit) * 100 : meter.used);
            const width = Math.max(4, Math.min(100, percent));
            return (
              <div key={meter.key} className="usage-meter-row">
                <div className="usage-meter-top">
                  <span>{meter.label}</span>
                  <span className="usage-meter-value">{formatMeterValue(meter)}</span>
                </div>
                <div className="usage-meter-track">
                  <div
                    className="usage-meter-fill"
                    style={{ width: `${width}%`, background: meterBarColor(meter.status) }}
                  />
                </div>
                {meter.resets_at && (
                  <div className="usage-meter-reset">Resets {new Date(meter.resets_at).toLocaleString()}</div>
                )}
              </div>
            );
          })}
        </div>
      ) : provider.error && provider.logged_in && !provider.from_cache ? (
        <p className="modal-hint">No cached usage data available.</p>
      ) : (
        !provider.error && <p className="modal-hint">No live usage meters returned.</p>
      )}

      {provider.breakdown.length > 0 && (
        <div className="usage-breakdown">
          <div className="usage-breakdown-title">Local activity by model (last 7 days)</div>
          {provider.breakdown.map((item) => (
            <div key={`${provider.provider}-${item.name}`} className="usage-breakdown-row">
              <div className="usage-breakdown-name">{item.name}</div>
              <div className="usage-breakdown-meta">
                <span>{breakdownLabel(item)}</span>
                {/* `share_percent` is null when the provider's measured total
                    was zero. `.toFixed(0)` threw on it and took the whole
                    modal with it; a measured 0 is still a measurement and
                    still prints. */}
                <span>
                  {item.share_percent === null ? (
                    <MutedDash reason="share of this provider's activity not measured" />
                  ) : (
                    `${item.share_percent.toFixed(0)}% share`
                  )}
                </span>
              </div>
              {/* No track at all for an unmeasured share: `Math.max(4, null)`
                  is 4, so the old expression drew a visible sliver for a share
                  that does not exist, and an empty track reads as zero. */}
              {item.share_percent !== null && (
                <div className="usage-meter-track">
                  <div
                    className="usage-meter-fill"
                    style={{ width: `${Math.max(4, item.share_percent)}%`, background: "var(--acc)" }}
                  />
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

export function UsageModal({ open, snapshot, isLoading, error, onClose, onRefresh }: UsageModalProps) {
  if (!open) {
    // Closed but mounted: the shell plays its exit with the last content it drew.
    return <ModalShell open={false} onDismiss={undefined} labelledBy="usage-modal-title">{null}</ModalShell>;
  }

  return (
    <ModalShell open onDismiss={isLoading ? undefined : onClose} labelledBy="usage-modal-title" panelClassName="usage-modal-panel">
      <div className="modal-header">
        <div>
          <div className="state-label">Providers</div>
          <h2 id="usage-modal-title" className="modal-title">
            Claude, Cursor &amp; Codex usage
          </h2>
          <p className="modal-subtitle">
            Subscription limits, configured models, and per-model activity
            {snapshot?.fetched_at ? ` · updated ${new Date(snapshot.fetched_at).toLocaleTimeString()}` : ""}
          </p>
        </div>
        <IconCloseButton disabled={isLoading} onClick={onClose} />
      </div>

      {/* The modal-level error sits beside the report, not inside the substitute pane:
          react-query keeps `data` across a failed refetch, so a Refresh that fails
          while stale numbers are on screen takes the region branch, and an error line
          living only in the other branch would never render — api/queryClient.ts
          suppresses the toast in exactly that case. */}
      {error ? (
        <p className="usage-modal-error" role="alert">
          {error.message}
        </p>
      ) : null}

      {/* Above the scrolling report, not in its Claude row: the fix stays in view
          while the report scrolls, and the report stays free of controls. */}
      {snapshot?.providers.some((provider) => provider.needs_login) ? (
        <UsageClaudeSignIn refreshing={isLoading} />
      ) : null}

      {snapshot && (snapshot.warnings.length > 0 || snapshot.providers.length > 0) ? (
        <div
          className="modal-body usage-modal-body scroll-focus-ring"
          role="group"
          aria-label="Usage by provider"
          tabIndex={0}
        >
          {snapshot.warnings.length ? (
            <div className="usage-warning-banner">
              {snapshot.warnings.map((warning) => (
                <div key={warning}>! {warning}</div>
              ))}
            </div>
          ) : null}
          {snapshot.providers.map((provider) => (
            <ProviderSection key={provider.provider} provider={provider} />
          ))}
        </div>
      ) : isLoading || !error ? (
        <div className="modal-body usage-modal-body usage-modal-empty" aria-busy={isLoading}>
          {isLoading ? (
            <p className="modal-hint">Loading usage…</p>
          ) : (
            <NothingYet line title="No provider has reported usage yet" action={null} />
          )}
        </div>
      ) : null}

      <div className="modal-footer">
        <Button variant="secondary" disabled={isLoading} onClick={onClose}>
          Close
        </Button>
        <Button variant="primary" disabled={isLoading} onClick={onRefresh}>
          {isLoading ? "Refreshing…" : "Refresh"}
        </Button>
      </div>
    </ModalShell>
  );
}
