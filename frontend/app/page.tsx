"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";

// Переход на «Сегодня» в браузере: у статической сборки (GitHub Pages) нет сервера для redirect().
export default function Home() {
  const router = useRouter();
  useEffect(() => router.replace("/today"), [router]);
  return (
    <p className="muted">
      <Link href="/today">Сегодня →</Link>
    </p>
  );
}
