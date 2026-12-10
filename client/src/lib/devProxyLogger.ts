// used-by: client/vite.config.ts - wraps the dev server's logger; the app never imports it
import type { Logger } from 'vite'

/**
 * Error codes that mean "the backend went away", which is what a reload looks like
 * from the proxy: open sockets are reset or ended (`ECONNRESET`, `EPIPE`), and
 * requests in the next minute are refused (`ECONNREFUSED`) until the new worker
 * listens. Every open page reconnects by itself once it is back.
 */
const BACKEND_GONE_CODES: ReadonlySet<string> = new Set(['ECONNRESET', 'EPIPE', 'ECONNREFUSED'])

/** After reporting a drop, further drops are counted rather than printed for this long. */
export const FOLD_WINDOW_MS = 10_000

function errorCode(error: unknown): string {
  return typeof error === 'object' && error !== null && 'code' in error ? String(error.code) : ''
}

/**
 * Fold the proxy's backend-gone errors into one line per burst.
 *
 * Vite prints each with a full stack, once per open socket and per refused
 * request, so every backend reload (which follow-main runs whenever main moves)
 * filled the terminal with errors that needed no action, and anything that did
 * need one scrolled past. Each burst still prints one line, saying how many it
 * folded from the burst before. Any other proxy error, and every error that is
 * not the proxy's, passes through untouched, stack and all.
 */
export function foldBackendRestarts(logger: Logger, now: () => number = Date.now): Logger {
  const print = logger.error.bind(logger)
  let foldUntil = 0
  let folded = 0
  logger.error = (message, options) => {
    const code = errorCode(options?.error)
    if (!message.includes('proxy') || !BACKEND_GONE_CODES.has(code)) {
      print(message, options)
      return
    }
    const at = now()
    if (at < foldUntil) {
      folded += 1
      return
    }
    const before = folded ? `; ${folded} more were folded in the last burst` : ''
    folded = 0
    foldUntil = at + FOLD_WINDOW_MS
    logger.warn(
      `backend connection dropped (${code}): it is likely reloading, and open pages reconnect on their own. ` +
        `Further drops are folded for ${FOLD_WINDOW_MS / 1000}s${before}.`,
      { timestamp: true },
    )
  }
  return logger
}
