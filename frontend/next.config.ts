import type { NextConfig } from "next";

// AUTH_MODE is fixed at BUILD time. "session" = the hosted Early Access build: one origin, cookie sessions, the browser
// calls /api/* on its own origin and Next proxies it to the FastAPI process on loopback (never exposed publicly).
const SESSION = process.env.NEXT_PUBLIC_AUTH_MODE === "session";
const BACKEND = `http://127.0.0.1:${process.env.BACKEND_INTERNAL_PORT || "8000"}`;

const SECURITY_HEADERS = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), payment=()" },
  { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
  {
    key: "Content-Security-Policy",
    value: [
      "default-src 'self'", "img-src 'self' blob: data:", "style-src 'self' 'unsafe-inline'", "script-src 'self' 'unsafe-inline'",
      "connect-src 'self'", "font-src 'self'", "object-src 'none'", "base-uri 'self'", "form-action 'self'", "frame-ancestors 'none'",
    ].join("; "),
  },
];

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  distDir: process.env.NEXT_DIST_DIR || ".next",   // lets a second (mock-provider) dev server run beside the demo
  output: "standalone",
  env: {
    // Hosted build: empty = same origin. Local development keeps the localhost default.
    NEXT_PUBLIC_API_URL: SESSION ? (process.env.NEXT_PUBLIC_API_URL ?? "") : (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"),
  },
  ...(SESSION
    ? {
        // Long-running requests (manual image generation can take ~3 minutes) must not be cut by the dev-proxy default (30 s).
        experimental: { proxyTimeout: 240_000 },
        async rewrites() {
          return [
            { source: "/api/:path*", destination: `${BACKEND}/api/:path*` },
            { source: "/health", destination: `${BACKEND}/health` },
          ];
        },
        async headers() {
          return [{ source: "/:path*", headers: SECURITY_HEADERS }];
        },
      }
    : {}),
};

export default nextConfig;
