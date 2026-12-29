/**
 * Type contract for the Rules tab tests. The implementer replaces this with
 * `AgentRulesTab.tsx` and deletes this declaration so the two cannot drift.
 */

type QuerySlice<T> = {
  data: T | undefined;
  isPending: boolean;
  isError: boolean;
  error: unknown;
  refetch: () => unknown;
};

export type AgentRulesTabProps = {
  slug: string;
  rules: QuerySlice<unknown>;
  breaks: QuerySlice<unknown>;
};

export declare function AgentRulesTab(props: AgentRulesTabProps): import("react").ReactNode;
