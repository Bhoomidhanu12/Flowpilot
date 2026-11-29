/** @type {import('next').NextConfig} */
// The web app proxies /api/v1 to the FlowPilot API, so the whole app works from one address
// (e.g. a Cloudflare Tunnel https://… URL). Direct access on :3000 still calls :8000 directly.
const API_INTERNAL_URL = (process.env.API_INTERNAL_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

const nextConfig = {
  async rewrites() {
    return [{ source: "/api/v1/:path*", destination: `${API_INTERNAL_URL}/api/v1/:path*` }];
  },
};

export default nextConfig;
