"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const ITEMS = [
  { href: "/today", label: "Сегодня" },
  { href: "/plan", label: "План" },
  { href: "/activities", label: "Тренировки" },
  { href: "/form", label: "Форма" },
  { href: "/alcohol", label: "Алкоголь" },
  { href: "/settings", label: "Настройки" },
  { href: "/import", label: "Импорт" },
];
export function Nav() {
  const path = usePathname();
  return (
    <header className="nav">
      <div className="container nav-inner">
        <Link href="/today" className="brand">
          Recova
        </Link>
        <nav>
          {ITEMS.map((i) => (
            <Link key={i.href} href={i.href} className={path.startsWith(i.href) ? "active" : undefined}>
              {i.label}
            </Link>
          ))}
        </nav>
      </div>
    </header>
  );
}
