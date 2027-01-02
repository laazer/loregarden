import { useEffect, useState } from "react";
import { ApiError } from "../api/http";
import { describeError } from "../state/toastStore";
import { api, type CIRunResult, type AutoFixAttempt } from "../api/client";

export interface CIStatusData {
  ciStatus: CIRunResult | null;
  autoFixHistory: AutoFixAttempt[];
  loading: boolean;
  error: string | null;
}

/**
 * Hook to fetch and poll CI status for a ticket.
 *
 * Polls every 10 seconds while CI is pending/failing.
 * Stops polling once CI passes, is skipped, or GitHub refused to run it.
 */
export function useCIStatus(ticketId: string): CIStatusData {
  const [ciStatus, setCIStatus] = useState<CIRunResult | null>(null);
  const [autoFixHistory, setAutoFixHistory] = useState<AutoFixAttempt[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Fetch CI status
  const fetchCIStatus = async () => {
    try {
      setLoading(true);
      setError(null);

      const { ci_status, auto_fix_history } = await api.ciStatus(ticketId);

      setCIStatus(ci_status);
      setAutoFixHistory(auto_fix_history || []);
    } catch (err) {
      // A 404 is the honest answer "this ticket has no CI". Anything else — a
      // 500, a dropped connection, an expired session — is a failure, and
      // reporting it as "no CI" hides a broken pipeline behind a blank panel.
      setCIStatus(null);
      setAutoFixHistory([]);
      setError(
        err instanceof ApiError && err.status === 404
          ? null
          : describeError(err, "Could not read CI status"),
      );
    } finally {
      setLoading(false);
    }
  };

  // Initial fetch
  useEffect(() => {
    fetchCIStatus();
  }, [ticketId]);

  // Poll while CI is pending or failing
  useEffect(() => {
    // `never_started` is settled, not in flight: GitHub refused to run the
    // jobs, so no answer a poll can fetch will change it. Left out, a refusal
    // was re-read every ten seconds forever — this ticket's own failure mode
    // in miniature.
    if (
      !ciStatus ||
      ciStatus.status === "passing" ||
      ciStatus.status === "skipped" ||
      ciStatus.status === "never_started"
    ) {
      return; // Stop polling
    }

    const interval = setInterval(() => {
      fetchCIStatus();
    }, 10_000); // Poll every 10 seconds

    return () => clearInterval(interval);
  }, [ciStatus?.status, ticketId]);

  return { ciStatus, autoFixHistory, loading, error };
}
