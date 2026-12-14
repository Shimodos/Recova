import type { NextConfig } from "next";

// Бэкенд FastAPI. Запросы /api/* проксируются туда, поэтому с телефона в локальной сети
// достаточно открыть http://<ip-компьютера>:3000.
const API_URL = process.env.GC_API_URL ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
  },
};

export default nextConfig;
