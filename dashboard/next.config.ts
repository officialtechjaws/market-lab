import type { NextConfig } from "next";

// Browser -> Next.js -> FastAPI. API_URL is the backend as seen from the Next.js server (Docker: http://api:8000).
const api = process.env.API_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${api}/api/:path*` }];
  },
};

export default nextConfig;
