import type { Metadata, Viewport } from "next";
import "./globals.css";

import { ServiceWorker } from "./_pwa/ServiceWorker";

export const metadata: Metadata = {
  title: "FlowPilot | Hospital Operations",
  description: "Human-approved operations copilot for government hospitals.",
  applicationName: "FlowPilot",
  appleWebApp: { capable: true, title: "FlowPilot", statusBarStyle: "default" },
  icons: { icon: "/icons/favicon-64.png", apple: "/icons/apple-touch-icon.png" },
  formatDetection: { telephone: false },
};

export const viewport: Viewport = {
  themeColor: "#087e79",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body>
        {children}
        <ServiceWorker />
      </body>
    </html>
  );
}
