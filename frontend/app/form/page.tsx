"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import {
  Area,
  Bar,
  BarChart,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  LineChart,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { ZoomCard, axisProps, hms, mmss, smooth, smoothExact, tickDay, tickFor, tooltipProps, usePalette } from "@/components/charts";
import { FormReviewCard } from "@/components/FormReview";
import { api, type Correlation } from "@/lib/api";

const RANGES = [
  { days: 90, label: "3 мес" },
  { days: 180, label: "6 мес" },
  { days: 365, label: "1 год" },
  { days: 730, label: "2 года" },
  { days: 3650, label: "10 лет" },
];

const H = 240;
const MARGIN = { top: 8, right: 12, left: -8, bottom: 0 };

function corrText(c: Correlation): string {
  if (c.r == null) return "мало данных";
  const strength = Math.abs(c.r) >= 0.7 ? "сильная" : Math.abs(c.r) >= 0.4 ? "умеренная" : "слабая";
  return `r = ${c.r.toFixed(2)} (${strength}, ${c.days} дн.)`;
}

export default function FormPage() {
  const [days, setDays] = useState(180);
  const p = usePalette();
  const q = useQuery({ queryKey: ["form", days], queryFn: () => api.form(days), placeholderData: keepPreviousData });
  const f = q.data;
  const ax = axisProps(p);
  const tt = tooltipProps(p);
  const grid = <CartesianGrid stroke={p.grid} vertical={false} />;
  const legend = <Legend wrapperStyle={{ fontSize: 13 }} iconType="plainline" />;
  const hrvRows = useMemo(
    () => (f?.health ?? []).map((h) => ({ ...h, band: h.hrv_lo != null && h.hrv_hi != null ? [h.hrv_lo, h.hrv_hi] : null })),
    [f?.health],
  );

  return (
    <>
      <div className="toolbar">
        <h1>Форма</h1>
        <div className="seg" role="group" aria-label="Период">
          {RANGES.map((r) => (
            <button key={r.days} className={r.days === days ? "active" : ""} onClick={() => setDays(r.days)}>
              {r.label}
            </button>
          ))}
        </div>
      </div>
      <FormReviewCard />
      {q.isError && <div className="banner error">{(q.error as Error).message}</div>}
      {!f ? (
        <p className="muted">Загрузка…</p>
      ) : (
        <div className={`charts ${q.isFetching ? "loading" : ""}`}>
          <ZoomCard
            title="Нагрузка: CTL, ATL, TSB"
            note="CTL — форма (42 дня), ATL — усталость (7 дней), TSB — свежесть на утро (вчерашние CTL − ATL). Единицы — TRIMP."
            data={f.load}
            xKey="date"
            empty={!f.load.length}
          >
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H + 30}>
                <LineChart data={rows} margin={MARGIN} {...h}>
                  {grid}
                  <XAxis dataKey="date" tickFormatter={tickFor(rows, "date")} minTickGap={40} {...ax} />
                  <YAxis {...ax} />
                  <ReferenceLine y={0} stroke={p.axis} />
                  <Tooltip {...tt} labelFormatter={(d) => tickDay(String(d))} formatter={(v) => Number(v).toFixed(0)} />
                  {legend}
                  <Line name="CTL" dataKey="ctl" stroke={p.s1} strokeWidth={2.5} {...smooth} />
                  <Line name="ATL" dataKey="atl" stroke={p.s2} strokeWidth={2} {...smooth} />
                  <Line name="TSB" dataKey="tsb" stroke={p.s3} strokeWidth={2} {...smooth} />
                  {sel}
                </LineChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <ZoomCard
            title="ACWR"
            note="Нагрузка за 7 дней к средней недельной за 28. Серая полоса 0,8–1,3 — безопасно; от 1,5 — опасная зона (Gabbett, 2016)."
            data={f.load}
            xKey="date"
            empty={!f.load.length}
          >
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H}>
                <LineChart data={rows} margin={MARGIN} {...h}>
                  {grid}
                  <XAxis dataKey="date" tickFormatter={tickFor(rows, "date")} minTickGap={40} {...ax} />
                  <YAxis domain={[0, "auto"]} {...ax} />
                  <ReferenceArea y1={0.8} y2={1.3} fill={p.band} fillOpacity={1} />
                  <ReferenceLine y={1.5} stroke={p.critical} strokeDasharray="4 4" label={{ value: "1,5", fill: p.ink2, fontSize: 12, position: "insideTopRight" }} />
                  <Tooltip {...tt} labelFormatter={(d) => tickDay(String(d))} formatter={(v) => Number(v).toFixed(2)} />
                  <Line name="ACWR" dataKey="acwr" stroke={p.ink} strokeWidth={2.5} connectNulls {...smooth} />
                  {sel}
                </LineChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <ZoomCard title="Беговой километраж по неделям" data={f.weekly_km} xKey="week" empty={!f.weekly_km.length}>
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H}>
                <BarChart data={rows} margin={MARGIN} {...h}>
                  {grid}
                  <XAxis dataKey="week" tickFormatter={tickFor(rows, "week")} minTickGap={40} {...ax} />
                  <YAxis {...ax} />
                  <Tooltip {...tt} cursor={{ fill: p.band }} labelFormatter={(d) => `неделя с ${tickDay(String(d))}`} formatter={(v) => [`${v} км`, "Бег"]} />
                  <Bar dataKey="km" fill={p.ink} radius={[6, 6, 0, 0]} isAnimationActive={false} />
                  {sel}
                </BarChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <ZoomCard
            title="Готовность: наш индекс и Garmin"
            note={`Сверка с Training Readiness: ${corrText(f.garmin_check.readiness_vs_garmin)}`}
            data={f.health}
            xKey="date"
            empty={!f.health.length}
          >
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H + 30}>
                <LineChart data={rows} margin={MARGIN} {...h}>
                  {grid}
                  <XAxis dataKey="date" tickFormatter={tickFor(rows, "date")} minTickGap={40} {...ax} />
                  <YAxis domain={[0, 100]} {...ax} />
                  <Tooltip {...tt} labelFormatter={(d) => tickDay(String(d))} />
                  {legend}
                  <Line name="Наш индекс" dataKey="index" stroke={p.s1} strokeWidth={2.5} connectNulls {...smooth} />
                  <Line name="Garmin" dataKey="garmin_score" stroke={p.s2} strokeWidth={2} connectNulls {...smooth} />
                  {sel}
                </LineChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <ZoomCard title="HRV ночью" note="Полоса — норма: среднее ± SD за 28 дней до дня, пунктир — среднее." data={hrvRows} xKey="date" empty={!f.health.some((x) => x.hrv)}>
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H}>
                <ComposedChart data={rows} margin={MARGIN} {...h}>
                  {grid}
                  <XAxis dataKey="date" tickFormatter={tickFor(rows, "date")} minTickGap={40} {...ax} />
                  <YAxis domain={["auto", "auto"]} {...ax} />
                  <Tooltip {...tt} labelFormatter={(d) => tickDay(String(d))} formatter={(v, name) => [Array.isArray(v) ? `${v[0]}–${v[1]} мс` : `${v} мс`, name]} />
                  <Area name="Норма" dataKey="band" stroke="none" fill={p.band} fillOpacity={1} connectNulls {...smooth} />
                  <Line name="Среднее 28 дн." dataKey="hrv_mean" stroke={p.ink2} strokeDasharray="4 4" strokeWidth={1} connectNulls {...smooth} />
                  <Line name="HRV" dataKey="hrv" stroke={p.ink} strokeWidth={2.5} connectNulls {...smooth} />
                  {sel}
                </ComposedChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <ZoomCard title="Пульс покоя" note="Пунктир — среднее за 28 дней до дня." data={f.health} xKey="date" empty={!f.health.some((x) => x.rhr)}>
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H}>
                <LineChart data={rows} margin={MARGIN} {...h}>
                  {grid}
                  <XAxis dataKey="date" tickFormatter={tickFor(rows, "date")} minTickGap={40} {...ax} />
                  <YAxis domain={["auto", "auto"]} {...ax} />
                  <Tooltip {...tt} labelFormatter={(d) => tickDay(String(d))} formatter={(v, name) => [`${v} уд/мин`, name]} />
                  <Line name="Среднее 28 дн." dataKey="rhr_mean" stroke={p.ink2} strokeDasharray="4 4" strokeWidth={1} connectNulls {...smooth} />
                  <Line name="Пульс покоя" dataKey="rhr" stroke={p.s2} strokeWidth={2.5} connectNulls {...smooth} />
                  {sel}
                </LineChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <ZoomCard
            title="Аэробная эффективность"
            note="Медианный темп кругов дорожного бега при пульсе 130–140 по неделям. Линия выше — быстрее при том же пульсе."
            data={f.aerobic_efficiency}
            xKey="week"
            empty={!f.aerobic_efficiency.length}
          >
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H}>
                <LineChart data={rows} margin={{ ...MARGIN, left: 0 }} {...h}>
                  {grid}
                  <XAxis dataKey="week" tickFormatter={tickFor(rows, "week")} minTickGap={40} {...ax} />
                  <YAxis reversed domain={["auto", "auto"]} tickFormatter={mmss} {...ax} />
                  <Tooltip {...tt} labelFormatter={(d) => `неделя с ${tickDay(String(d))}`} formatter={(v) => [`${mmss(Number(v))}/км`, "Темп"]} />
                  <Line dataKey="pace_s_per_km" stroke={p.ink} strokeWidth={2.5} {...smoothExact} dot={{ r: 3, fill: p.ink, strokeWidth: 0 }} />
                  {sel}
                </LineChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <ZoomCard
            title="Дрейф пульса на пробежках от часа"
            note="Pa:HR по Фрилу: насколько падает скорость/пульс во второй половине. До 5% — хорошая аэробная выносливость."
            data={f.decoupling}
            xKey="date"
            empty={!f.decoupling.length}
          >
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H}>
                <BarChart data={rows} margin={MARGIN} {...h}>
                  {grid}
                  <XAxis dataKey="date" tickFormatter={tickDay} minTickGap={30} {...ax} />
                  <YAxis tickFormatter={(v) => `${v}%`} {...ax} />
                  <ReferenceLine y={5} stroke={p.critical} strokeDasharray="4 4" label={{ value: "5%", fill: p.ink2, fontSize: 12, position: "insideTopRight" }} />
                  <Tooltip {...tt} cursor={{ fill: p.band }} labelFormatter={(d) => tickDay(String(d))} formatter={(v, _n, item) => [`${v}% · ${(item.payload as { km: number }).km} км`, "Дрейф"]} />
                  <Bar dataKey="decoupling_pct" fill={p.ink} radius={[6, 6, 0, 0]} isAnimationActive={false} />
                  {sel}
                </BarChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <ZoomCard title="VO2max (Garmin)" data={f.vo2max_marathon} xKey="week" empty={!f.vo2max_marathon.some((v) => v.vo2max)}>
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H}>
                <LineChart data={rows} margin={MARGIN} {...h}>
                  {grid}
                  <XAxis dataKey="week" tickFormatter={tickFor(rows, "week")} minTickGap={40} {...ax} />
                  <YAxis domain={["auto", "auto"]} {...ax} />
                  <Tooltip {...tt} labelFormatter={(d) => `неделя с ${tickDay(String(d))}`} formatter={(v) => [String(v), "VO2max"]} />
                  <Line dataKey="vo2max" stroke={p.ink} strokeWidth={2.5} connectNulls {...smoothExact} />
                  {sel}
                </LineChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <ZoomCard title="Прогноз на марафон (Garmin)" note="Ниже — быстрее." data={f.vo2max_marathon} xKey="week" empty={!f.vo2max_marathon.some((v) => v.marathon_s)}>
            {(rows, h, sel) => (
              <ResponsiveContainer width="100%" height={H}>
                <LineChart data={rows} margin={{ ...MARGIN, left: 8 }} {...h}>
                  {grid}
                  <XAxis dataKey="week" tickFormatter={tickFor(rows, "week")} minTickGap={40} {...ax} />
                  <YAxis domain={["auto", "auto"]} tickFormatter={hms} width={64} {...ax} />
                  <Tooltip {...tt} labelFormatter={(d) => `неделя с ${tickDay(String(d))}`} formatter={(v) => [hms(Number(v)), "Марафон"]} />
                  <Line dataKey="marathon_s" stroke={p.s2} strokeWidth={2.5} connectNulls {...smoothExact} />
                  {sel}
                </LineChart>
              </ResponsiveContainer>
            )}
          </ZoomCard>

          <section className="card">
            <div className="chart-title">Сверка с расчётами Garmin</div>
            <p className="muted small">Корреляция наших рядов с рядами, которые посчитал сам Garmin, с {tickDay(f.garmin_check.since)}.</p>
            <ul>
              {[f.garmin_check.atl_vs_garmin_acute, f.garmin_check.acwr_vs_garmin, f.garmin_check.readiness_vs_garmin].map((c) => (
                <li key={c.label}>
                  {c.label}: <strong>{corrText(c)}</strong>
                </li>
              ))}
            </ul>
          </section>
        </div>
      )}
    </>
  );
}
