import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { claudeLoginApi, type ClaudeLoginResponse } from "../api/claudeLoginApi";
import { api } from "../api/client";
import type { UsageSnapshot } from "../api/usageTypes";
import { pushToast } from "../state/toastStore";

const QUERY_KEY = ["claude-login"];
const USAGE_KEY = ["usage"];
const WAITING_POLL_MS = 2000;

/**
 * The `claude auth login` the server runs: its state, and the three things a
 * person does to it. One login exists per server, so the Settings tab and the
 * Usage modal follow the same one.
 */
export function useClaudeLogin() {
  const qc = useQueryClient();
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
    onSuccess: store,
  });
  const submit = useMutation({
    meta: { errorTitle: "Submit Claude login code" },
    mutationFn: (code: string) => claudeLoginApi.submitCode(code),
    onSuccess: store,
  });
  const cancel = useMutation({
    meta: { errorTitle: "Cancel Claude login" },
    mutationFn: () => claudeLoginApi.cancel(),
    onSuccess: store,
  });

  const phase = login.data?.session.phase;
  const finishedAt = login.data?.session.finished_at ?? null;
  const previousPhase = useRef(phase);
  useEffect(() => {
    const finishedHere = previousPhase.current === "waiting" && phase === "succeeded";
    previousPhase.current = phase;
    if (finishedHere) {
      pushToast({ tone: "success", title: "Claude", message: "Claude Code is logged in." });
    }
    // Also when it finished while nothing was mounted to see it: a reading taken
    // before the login still says "expired".
    const usage = qc.getQueryData<UsageSnapshot>(USAGE_KEY);
    const usagePredatesLogin =
      phase === "succeeded" &&
      finishedAt !== null &&
      usage !== undefined &&
      Date.parse(usage.fetched_at) < Date.parse(finishedAt);
    if (finishedHere || usagePredatesLogin) {
      // Forced: a plain refetch is answered from the server's two-minute cache.
      void qc.prefetchQuery({
        queryKey: USAGE_KEY,
        queryFn: () => api.usage(true),
        meta: { errorTitle: "Load usage" },
      });
    }
  }, [phase, finishedAt, qc]);

  return {
    login,
    phase,
    start,
    submit,
    cancel,
    busy: start.isPending || submit.isPending || cancel.isPending,
  };
}

export type ClaudeLogin = ReturnType<typeof useClaudeLogin>;
