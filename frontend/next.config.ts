import type { NextConfig } from "next";

// Два режима.
// Локальный (по умолчанию): запросы /api/* проксируются в FastAPI, поэтому с телефона
// в локальной сети достаточно открыть http://<ip-компьютера>:3000.
// Статический (GC_STATIC_EXPORT=1): папка out/ для GitHub Pages. Прокси там нет,
// сайт ходит в облачный API напрямую по NEXT_PUBLIC_GC_API_URL.
const API_URL = process.env.GC_API_URL ?? "http://127.0.0.1:8000";
const STATIC = process.env.GC_STATIC_EXPORT === "1";

const nextConfig: NextConfig = STATIC
  ? {
      output: "export",
      // сайт проекта открывается по адресу https://<user>.github.io/<repo>/
      basePath: process.env.GC_BASE_PATH ?? "",
      // /today → today/index.html: Pages отдаёт такие папки без настройки сервера
      trailingSlash: true,
    }
  : {
      async rewrites() {
        return [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
      },
    };

export default nextConfig;
