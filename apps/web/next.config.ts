import type { NextConfig } from "next";

// The browser only talks to this dashboard (localhost:3000). /api/* is passed on to the Core API on
// 127.0.0.1:8010, so the sign-in cookie stays same-origin and the API needs no CORS opening.
const API = process.env.AICO_API_URL ?? "http://127.0.0.1:8010";

const nextConfig: NextConfig = {
  poweredByHeader: false,
  compress: false, // compression would buffer the live event stream
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API}/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
        ],
      },
      {
        // Phone app service worker: always fetched fresh, only same-origin scripts.
        source: "/sw.js",
        headers: [
          { key: "Content-Type", value: "application/javascript; charset=utf-8" },
          { key: "Cache-Control", value: "no-cache, no-store, must-revalidate" },
          { key: "Content-Security-Policy", value: "default-src 'self'; script-src 'self'" },
        ],
      },
    ];
  },
};

export default nextConfig;
