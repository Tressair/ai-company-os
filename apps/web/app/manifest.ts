import type { MetadataRoute } from "next";

// Phone app (installable web app). On Android, Chrome offers "Install app" for this dashboard once it is
// opened over https (the private remote access in docs/REMOTE_ACCESS.md). It then opens full screen from a
// home screen icon. No app store, no fee. See docs/PHONE_APP.md.
export default function manifest(): MetadataRoute.Manifest {
  return {
    id: "/",
    name: "AI Company OS",
    short_name: "AI Company",
    description: "Founder Command Center for the AI Company OS",
    start_url: "/",
    scope: "/",
    display: "standalone",
    orientation: "portrait",
    background_color: "#040915",
    theme_color: "#040915",
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
      { src: "/icons/maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
    shortcuts: [
      { name: "Approvals", url: "/approvals", icons: [{ src: "/icons/icon-192.png", sizes: "192x192" }] },
      { name: "Activity", url: "/activity", icons: [{ src: "/icons/icon-192.png", sizes: "192x192" }] },
    ],
  };
}
