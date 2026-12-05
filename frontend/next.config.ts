import type { NextConfig } from "next";

// Proxy /api to the backend so auth cookies stay same-origin in dev and prod.
const API_URL = process.env.API_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  // Version-skew protection: an app left open (or resumed from the iOS app
  // switcher) across a deploy does a full reload on its next navigation
  // instead of asking for chunks that no longer exist. The Dockerfile passes
  // one id per image build; unset (local dev) the option is simply off.
  deploymentId: process.env.DEPLOYMENT_ID || undefined,
  // Heavy endpoints (reconciliation runs over migrated backlogs, large
  // imports) can exceed the rewrite proxy's 30s default.
  experimental: {
    proxyTimeout: 180_000,
    // `next dev` would otherwise write upgrade instructions into AGENTS.md.
    agentUpgrade: false,
  },
  // Same for the agent rules `next dev` generates (AGENTS.md).
  agentRules: false,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
  },
  // The API sets X-Frame-Options in its own middleware, but Caddy serves every
  // non-/api path from Next, so those headers never reach a page like
  // /oauth/consent — the one screen where a single click grants an assistant
  // access to the books.
  //
  // Nothing is exploitable today: the session cookie is SameSite=Lax, so a
  // cross-site iframe loads the page without it, the request for the pending
  // authorization 401s and the button never renders. But that means the entire
  // defense rests on one cookie attribute. The day somebody sets SameSite=None
  // for an embed, this becomes a one-click account takeover in a frame where
  // the victim cannot even see the "unverified application" warning.
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
          { key: "X-Frame-Options", value: "DENY" },
        ],
      },
    ];
  },
};

export default nextConfig;
