import type { NextConfig } from "next";

// The browser only talks to this dashboard (localhost:3000). /api/* is passed on to the Core API on
// 127.0.0.1:8000, so the sign-in cookie stays same-origin and the API needs no CORS opening.
const API = process.env.AICO_API_URL ?? "http://127.0.0.1:8000";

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
    ];
  },
};

export default nextConfig;
