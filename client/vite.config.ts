import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { createLogger, defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import { foldBackendRestarts } from './src/lib/devProxyLogger.ts'

const clientDir = fileURLToPath(new URL('.', import.meta.url))

// Stamps the checkout's commit into index.html as the page is served (on every
// load in dev, once in a build), so the page can say which build it loaded:
// Vite serves the checkout's files, but an open tab keeps the modules it
// loaded until it is refreshed (`services/running_version.py`). An unreadable
// commit stamps nothing, and the page says its version is unknown.
function stampCommit(): Plugin {
  return {
    name: 'loregarden-stamp-commit',
    transformIndexHtml(html) {
      let commit = ''
      try {
        commit = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: clientDir, encoding: 'utf8' }).trim()
      } catch (err) { // silent-ok: no stamp means Machine → Versions says this page's version is unknown, and this warning names why
        console.warn(`loregarden: could not read the checkout's commit for index.html: ${String(err)}`)
      }
      return commit
        ? html.replace('</head>', `    <meta name="loregarden-commit" content="${commit}" />\n  </head>`)
        : html
    },
  }
}

// The server this client talks to. The main server by default; a client
// launched from the Local instances panel is handed a branch server's URL here
// (services/local_instances.py), which is how a UI change runs against a
// server change without either touching main.
const apiTarget = (process.env.LOREGARDEN_API_TARGET || 'http://127.0.0.1:8000').replace(/\/$/, '')
const socketTarget = apiTarget.replace(/^http/, 'ws')

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), stampCommit()],
  // A backend reload resets every proxied socket; one line per burst, not a stack per socket.
  customLogger: foldBackendRestarts(createLogger()),
  server: {
    // Loopback unless asked otherwise, matching scripts/dev-server.sh. Set
    // LOREGARDEN_DEV_HOST=0.0.0.0 to serve the local network.
    host: process.env.LOREGARDEN_DEV_HOST || undefined,
    proxy: {
      '/api': apiTarget,
      '/health': apiTarget,
      // The sockets too, so a browser that is not on this machine can reach the
      // whole app through one origin. Serving the API on a second origin works
      // over loopback but not always over the network: a page fetching a LAN
      // address cross-origin is blocked outright by some browsers, before CORS
      // is ever consulted.
      '/ws': { target: socketTarget, ws: true },
      '/terminal': { target: socketTarget, ws: true },
    },
  },
})
