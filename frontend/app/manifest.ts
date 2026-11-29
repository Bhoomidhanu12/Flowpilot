import type { MetadataRoute } from "next";

/** Installable app: Chrome/Edge "Install FlowPilot", Android/iOS "Add to Home screen". */
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "FlowPilot – Hospital Operations",
    short_name: "FlowPilot",
    description: "Hospital operations copilot: beds, OPD, scribe, handover, reports. Humans approve every change.",
    start_url: "/",
    scope: "/",
    display: "standalone",
    orientation: "any",
    background_color: "#f8fafc",
    theme_color: "#087e79",
    lang: "en-IN",
    categories: ["medical", "productivity"],
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
      { src: "/icons/maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
    shortcuts: [
      { name: "Command centre", url: "/command", icons: [{ src: "/icons/icon-192.png", sizes: "192x192" }] },
      { name: "AI scribe", url: "/doctor", icons: [{ src: "/icons/icon-192.png", sizes: "192x192" }] },
      { name: "Nurse handover", url: "/nurse", icons: [{ src: "/icons/icon-192.png", sizes: "192x192" }] },
      { name: "Bed board", url: "/beds", icons: [{ src: "/icons/icon-192.png", sizes: "192x192" }] },
      { name: "OPD registration", url: "/opd", icons: [{ src: "/icons/icon-192.png", sizes: "192x192" }] },
    ],
  };
}
