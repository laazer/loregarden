import { request } from "./http";

/** One ranked hit from the composer's `@` path picker. */
export interface EditorPathMatch {
  name: string;
  repo_path: string;
  kind: "directory" | "file";
}

/** What the chat composers' `@` references talk to: workspace path lookup for
 * the reference picker. Workspace-scoped; it belongs to no one conversation. */
export const composerApi = {
  /** Ranked files and folders for the `@` picker; an empty query lists the top level. */
  editorSearch: (slug: string, query: string, contextRoot?: string) => {
    const q = new URLSearchParams({ q: query });
    if (contextRoot) q.set("context_root", contextRoot);
    return request<EditorPathMatch[]>(
      `/api/workspaces/${encodeURIComponent(slug)}/editor/search?${q}`,
    );
  },
};
