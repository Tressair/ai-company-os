import type { Metadata, Viewport } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AI Company OS · Command Center",
  description: "Founder dashboard for the AI Company OS",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = { themeColor: "#040915", width: "device-width", initialScale: 1 };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="font-sans antialiased">{children}</body>
    </html>
  );
}
