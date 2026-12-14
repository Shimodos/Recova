"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { SyncPanel } from "@/components/SyncPanel";
import { api } from "@/lib/api";
import { RUN_SPORTS, date, duration, km, localTime, num, pace, sportLabel } from "@/lib/format";

const PAGE = 50;

const FILTERS = [
  { value: "", label: "Все" },
  { value: RUN_SPORTS.join(","), label: "Бег (все виды)" },
];

// useSearchParams — внутри Suspense (документация Next.js 16: use-search-params.md, «Prerendering»)
export default function ActivitiesPage() {
  return (
    <Suspense fallback={<p className="muted">Загрузка…</p>}>
      <Activities />
    </Suspense>
  );
}

/** Страница и фильтр — в адресе (?page=3&sport=running): после тренировки «Назад» и «← Все тренировки» возвращают туда же. */
function Activities() {
  const params = useSearchParams();
  const router = useRouter();
  const sport = params.get("sport") ?? "";
  const page = Math.max(0, (Number(params.get("page")) || 1) - 1);
  const query = (s: string, p: number) => {
    const q = new URLSearchParams();
    if (s) q.set("sport", s);
    if (p > 0) q.set("page", String(p + 1));
    return q.toString();
  };
  const go = (s: string, p: number) => {
    const q = query(s, p);
    router.replace(q ? `/activities?${q}` : "/activities");
  };
  const here = query(sport, page);

  const sports = useQuery({ queryKey: ["sports"], queryFn: api.sports });
  const list = useQuery({
    queryKey: ["activities", sport, page],
    queryFn: () => api.activities({ sport: sport || undefined, limit: PAGE, offset: page * PAGE }),
    placeholderData: keepPreviousData,
  });

  const total = list.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE));
  const options = [...FILTERS, ...(sports.data ?? []).map((s) => ({ value: s.sport, label: `${sportLabel(s.sport)} (${s.count})` }))];

  return (
    <>
      <SyncPanel />
      <div className="toolbar">
        <h1>Тренировки</h1>
        <select
          value={sport}
          onChange={(e) => go(e.target.value, 0)}
          aria-label="Вид спорта"
        >
          {options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
        <span className="muted">{total} шт.</span>
      </div>

      {list.isError && <div className="banner error">{(list.error as Error).message}</div>}

      <div className="table-wrap">
        <table className="activities">
          <thead>
            <tr>
              <th>Дата</th>
              <th>Вид</th>
              <th className="hide-sm">Название</th>
              <th className="num">Дистанция</th>
              <th className="num">Время</th>
              <th className="num">Темп</th>
              <th className="num">Пульс</th>
              <th className="num hide-sm">Нагрузка</th>
            </tr>
          </thead>
          <tbody>
            {list.data?.items.map((a) => (
              <tr key={a.id}>
                <td>
                  <Link href={here ? `/activities/view?id=${a.id}&from=${encodeURIComponent(here)}` : `/activities/view?id=${a.id}`}>{date(a.local_date)}</Link>
                  <span className="muted small"> {localTime(a.start_time_local)}</span>
                </td>
                <td>{sportLabel(a.sport)}</td>
                <td className="hide-sm ellipsis">{a.name}</td>
                <td className="num">{km(a.distance_m)}</td>
                <td className="num">{duration(a.duration_s)}</td>
                <td className="num">{pace(a.avg_pace_s_per_km)}</td>
                <td className="num">{num(a.avg_hr)}</td>
                <td className="num hide-sm">{num(a.training_load)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="pager">
        <button className="btn ghost" disabled={page === 0} onClick={() => go(sport, page - 1)}>
          ← Новее
        </button>
        <span className="muted">
          {page + 1} / {pages}
        </span>
        <button className="btn ghost" disabled={page + 1 >= pages} onClick={() => go(sport, page + 1)}>
          Старше →
        </button>
      </div>
    </>
  );
}
