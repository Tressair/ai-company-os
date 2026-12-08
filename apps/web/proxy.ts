import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

// Milestone 6 phase 6.6. Every /api request the dashboard passes on to the Core API:
// - loses any Authorization header: through the dashboard (which may be reachable from a phone over the
//   private network) only the signed session cookie counts, so the two-step sign-in cannot be skipped by
//   sending the raw founder token;
// - is marked with x-aico-via-dashboard, so the API refuses the raw token on this path even if a header
//   ever got through.
export function proxy(request: NextRequest) {
  const headers = new Headers(request.headers);
  headers.delete("authorization");
  headers.set("x-aico-via-dashboard", "1");
  return NextResponse.next({ request: { headers } });
}

export const config = {
  matcher: "/api/:path*",
};
