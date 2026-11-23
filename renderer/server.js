'use strict';
/*
 * Isolated Playwright server for JavaScript rendering.
 *
 * This container has NO network egress (it sits on an internal-only Docker network), holds no secrets and runs as the
 * non-root `pwuser`. The worker connects with `chromium.connect()` and answers EVERY request the browser makes
 * through its own SafeFetcher (route.fulfill). The browser itself never needs - and never gets - network access.
 *
 * Fixed here, NOT overridable by the client:
 *   - the Chromium sandbox stays ENABLED (`chromiumSandbox: true`; there is no fallback to a sandbox-less mode);
 *   - name resolution is disabled inside the browser (`--host-resolver-rules`), so even a request that escaped
 *     interception could not resolve a host;
 *   - headless only; the WebSocket path is fixed.
 */
const { chromium } = require('playwright');

const PORT = Number(process.env.RENDERER_PORT || 3000);
const WS_PATH = 'render';

async function main() {
  const server = await chromium.launchServer({
    headless: true,
    chromiumSandbox: true,
    host: '0.0.0.0',
    port: PORT,
    wsPath: WS_PATH,
    args: [
      '--host-resolver-rules=MAP * ~NOTFOUND',
      '--disable-background-networking',
      '--disable-component-update',
      '--disable-sync',
      '--no-first-run',
      '--no-default-browser-check',
      '--mute-audio',
    ],
  });
  console.log(`renderer ready: ${server.wsEndpoint()} (sandbox on, uid ${process.getuid()})`);
  const stop = async () => { try { await server.close(); } finally { process.exit(0); } };
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
}

main().catch((err) => {
  console.error(`renderer failed to start: ${err && err.message ? err.message.split('\n')[0] : err}`);
  process.exit(1);
});
