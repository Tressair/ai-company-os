"use client";

import { useEffect } from "react";

// Registers the phone app's service worker (public/sw.js). Browsers only allow it on https or on localhost,
// and only the production build registers it, so `next dev` is never affected.
export function RegisterServiceWorker() {
  useEffect(() => {
    if (process.env.NODE_ENV !== "production") return;
    if (!("serviceWorker" in navigator) || !window.isSecureContext) return;
    navigator.serviceWorker.register("/sw.js", { scope: "/", updateViaCache: "none" }).catch(() => {
      /* the dashboard works the same without it */
    });
  }, []);
  return null;
}
