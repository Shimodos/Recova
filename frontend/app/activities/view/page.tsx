"use client";

import { useQuery } from "@tanstack/react-query";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { api } from "@/lib/api";

// карта — только в браузере: Leaflet работает с window
const RouteMap = dynamic(() => import("@/components/RouteMap").then((m) => m.RouteMap), { ssr: false });
import { date, duration, km, localTime, num, pace, sportLabel } from "@/lib/format";

const ZONE_NAMES = ["Ниже Z1", "Z1", "Z2", "Z3", "Z4", "Z5"];

/** «← Все тренировки» ведёт на страницу и фильтр списка, с которых пришли (?from=page=3&sport=…). */
function BackLink() {
  const from = useSearchParams().get("from");
  return <Link href={from ? `/activities?${from}` : "/activities"}>← Все тренировки</Link>;
}

// Адрес /activities/view?id=… вместо /activities/[id]: статической сборке (GitHub Pages)
// нужен заранее известный список страниц, а id тренировок появляются после сборки.
export default function ActivityPage() {
  return (
    <Suspense fallback={<p className="muted">Загрузка…</p>}>
      <Activity />
    </Suspense>
  );
}

function Activity() {
  const id = useSearchParams().get("id") ?? "";
  const q = useQuery({ queryKey: ["activity", id], queryFn: () => api.activity(id), enabled: !!id });
  const track = useQuery({ queryKey: ["activity-track", id], queryFn: () => api.activityTrack(id), enabled: !!q.data?.has_fit, staleTime: Infinity });

  if (!id) return <div className="banner error">Не указана тренировка.</div>;
  if (q.isError) return <div className="banner error">{(q.error as Error).message}</div>;
  if (!q.data) return <p className="muted">Загрузка…</p>;
  const a = q.data;

  const zones = (a.hr_zones_s ?? []).slice(0, 6);
  const zoneTotal = zones.reduce((s, z) => s + z, 0);

  const stats: [string, string][] = [
    ["Дистанция", km(a.distance_m)],
    ["Время", duration(a.duration_s)],
    ["Темп", pace(a.avg_pace_s_per_km)],
    ["Пульс ср./макс.", `${num(a.avg_hr)} / ${num(a.max_hr)}`],
    ["Каденс", num(a.avg_cadence_spm, 0, " шаг/мин")],
    ["Набор высоты", num(a.elevation_gain_m, 0, " м")],
    ["Training Effect", `${num(a.te_aerobic, 1)} аэр. / ${num(a.te_anaerobic, 1)} анаэр.`],
    ["Нагрузка Garmin", num(a.training_load)],
  ];

  return (
    <>
      <p>
        <Suspense fallback={<Link href="/activities">← Все тренировки</Link>}>
          <BackLink />
        </Suspense>
      </p>
      <h1>{a.name ?? sportLabel(a.sport)}</h1>
      <p className="muted">
        {sportLabel(a.sport)} · {date(a.local_date)} {localTime(a.start_time_local)} · источник: {a.source === "api" ? "Garmin Connect" : "архив"}
        {!a.has_fit && " · FIT нет"}
      </p>

      <div className="stats compact">
        {stats.map(([label, value]) => (
          <div key={label} className="card stat">
            <div className="stat-value">{value}</div>
            <div className="stat-label">{label}</div>
          </div>
        ))}
      </div>

      {a.has_fit && (
        <section>
          <h2>Маршрут</h2>
          {track.isLoading && <p className="muted">Читаю трек…</p>}
          {track.isError && <div className="banner error">{(track.error as Error).message}</div>}
          {track.data && (track.data.points.length > 1 ? <RouteMap track={track.data} /> : <p className="muted">Карты нет: {track.data.reason}.</p>)}
        </section>
      )}

      {zoneTotal > 0 && (
        <section>
          <h2>Время в пульсовых зонах</h2>
          <div className="zones">
            {zones.map((z, i) => (
              <div key={i} className="zone-row">
                <span className="zone-name">{ZONE_NAMES[i]}</span>
                <div className="zone-bar">
                  <div className={`zone-fill z${i}`} style={{ width: `${(z / zoneTotal) * 100}%` }} />
                </div>
                <span className="num small">
                  {duration(z)} · {Math.round((z / zoneTotal) * 100)}%
                </span>
              </div>
            ))}
          </div>
        </section>
      )}

      <section>
        <h2>Круги ({a.laps.length})</h2>
        {a.laps.length === 0 ? (
          <p className="muted">Кругов нет: у тренировки нет FIT-файла.</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th className="num">#</th>
                  <th className="num">Дистанция</th>
                  <th className="num">Время</th>
                  <th className="num">Темп</th>
                  <th className="num">Пульс</th>
                  <th className="num hide-sm">Макс.</th>
                  <th className="num hide-sm">Каденс</th>
                </tr>
              </thead>
              <tbody>
                {a.laps.map((l) => (
                  <tr key={l.idx}>
                    <td className="num">{l.idx + 1}</td>
                    <td className="num">{km(l.distance_m)}</td>
                    <td className="num">{duration(l.duration_s)}</td>
                    <td className="num">{pace(l.avg_pace_s_per_km)}</td>
                    <td className="num">{num(l.avg_hr)}</td>
                    <td className="num hide-sm">{num(l.max_hr)}</td>
                    <td className="num hide-sm">{num(l.avg_cadence_spm)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
