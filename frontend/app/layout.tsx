import type { Metadata, Viewport } from "next";
import { Inter, Unbounded } from "next/font/google";
import type { ReactNode } from "react";
import { Nav } from "@/components/Nav";
import { TokenGate } from "@/components/TokenGate";
import { Providers } from "./providers";
import "./globals.css";

// Широкий геометрический для заголовков и крупных цифр, Inter — для текста; оба с кириллицей.
const display = Unbounded({ subsets: ["latin", "cyrillic"], weight: ["400", "500", "600"], variable: "--font-display", display: "swap" });
const body = Inter({ subsets: ["latin", "cyrillic"], variable: "--font-body", display: "swap" });

export const metadata: Metadata = { title: "Recova" };
export const viewport: Viewport = { width: "device-width", initialScale: 1, themeColor: "#e6e6e9" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="ru" className={`${display.variable} ${body.variable}`}>
      <body>
        <Providers>
          <Nav />
          <main className="container">
            <TokenGate>{children}</TokenGate>
          </main>
        </Providers>
      </body>
    </html>
  );
}
