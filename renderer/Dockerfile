# Isolated Playwright server (Chromium) for JavaScript rendering. Pinned by digest: Playwright 1.60.0 / Chromium 1223,
# Ubuntu 24.04. The worker's Python client must be the SAME Playwright version (backend/requirements.txt).
# Runs as the non-root `pwuser` with the Chromium sandbox ENABLED. No secrets, no egress (see docker-compose.yml).
FROM mcr.microsoft.com/playwright:v1.60.0-noble@sha256:9bd26ad900bb5e0f4dee75839e957a89ae89c2b7ab1e76050e559790e946b948

WORKDIR /srv
ENV NODE_ENV=production \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
 && node -e "const v=require('playwright/package.json').version; if (v!=='1.60.0') { console.error('unexpected playwright '+v); process.exit(1); }" \
 && chmod -R a-w node_modules

COPY server.js healthcheck.js ./

USER pwuser
CMD ["node", "server.js"]
