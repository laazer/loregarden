/** Home hero → Baxter chat prompt hand-off. */
export const HOME_BAXTER_PROMPT_KEY = "loregarden.homeBaxterPrompt";

/** @deprecated Prefer HOME_BAXTER_PROMPT_KEY */
export const HOME_BAXTER_BRIEF_KEY = HOME_BAXTER_PROMPT_KEY;

export function chatPath(): string {
  return "/chat";
}

/**
 * The shareable URL of one Baxter thread. A session id resolves only within its
 * scope's archive (`lib/chatScope`), so the scope is part of the link.
 * An empty id is the chat page itself.
 */
export function chatSessionPath(scope: string, sessionId: string): string {
  if (!sessionId) return chatPath();
  return `/chat/${encodeURIComponent(sessionId)}?scope=${encodeURIComponent(scope)}`;
}

export function takeHomeBaxterPrompt(): string {
  try {
    const prompt = sessionStorage.getItem(HOME_BAXTER_PROMPT_KEY)?.trim() ?? "";
    if (prompt) sessionStorage.removeItem(HOME_BAXTER_PROMPT_KEY);
    return prompt;
  } catch {
    return "";
  }
}

export function stashHomeBaxterPrompt(prompt: string): void {
  const content = prompt.trim();
  if (!content) return;
  try {
    sessionStorage.setItem(HOME_BAXTER_PROMPT_KEY, content);
  } catch {
    /* silent-ok: private mode blocks sessionStorage; the chat still opens, the
       draft simply does not prefill, and the user retypes it. */
  }
}

/**
 * The workspaces picked in Home's composer, carried to the chat page with the
 * prompt so the hand-off's new thread covers them (`lib/chatWorkspaces`).
 * Held in memory beside the files, for the same one in-app navigation; `null`
 * is "nothing picked", which keeps the chat page's own scope.
 */
let stashedWorkspaces: string[] | null = null;

export function stashHomeBaxterWorkspaces(slugs: readonly string[] | null): void {
  stashedWorkspaces = slugs === null ? null : [...slugs];
}

export function takeHomeBaxterWorkspaces(): string[] | null {
  const slugs = stashedWorkspaces;
  stashedWorkspaces = null;
  return slugs;
}

/**
 * Files attached on Home, carried to the chat page with the prompt.
 *
 * Held in memory rather than beside the prompt in sessionStorage: a `File`
 * does not serialise, and the hand-off is one in-app navigation. A reload in
 * between drops them, which is also what a reload does to any composer's tray.
 */
let stashedFiles: File[] = [];

export function stashHomeBaxterFiles(files: File[]): void {
  stashedFiles = [...files];
}

export function takeHomeBaxterFiles(): File[] {
  const files = stashedFiles;
  stashedFiles = [];
  return files;
}
