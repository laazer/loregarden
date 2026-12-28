import { useQueryClient, type QueryKey } from "@tanstack/react-query";
import { useState } from "react";

/**
 * A page's Refresh button: re-reads every query under `keys`.
 *
 * Its own state, not `useIsFetching`: approvals and instances poll every few
 * seconds, which kept a button reading "Refreshing…" nobody had pressed.
 */
export function usePageRefresh(keys: readonly QueryKey[]) {
  const queryClient = useQueryClient();
  const [refreshing, setRefreshing] = useState(false);
  const refresh = () => {
    setRefreshing(true);
    void Promise.allSettled(keys.map((queryKey) => queryClient.invalidateQueries({ queryKey }))).finally(() =>
      setRefreshing(false),
    );
  };
  return { refreshing, refresh };
}
