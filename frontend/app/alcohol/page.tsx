"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ChartCard, ZoomCard, axisProps, tickMonth, tooltipProps, usePalette } from "@/components/charts";
import { api, type AlcoholClass, type AlcoholEffect, type AlcoholNight } from "@/lib/api";
import { DAYS_SHORT } from "@/lib/format";

const WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"];

const H = 220;
const MARGIN = { top: 8, right: 12, left: -16, bottom: 0 };

// порций по 12 г спирта: бокал вина (150 мл, 12%) ≈ 1,4; бутылка сухого (750 мл, 13%) ≈ 6
const DOSES = [
  { drinks: 0, label: "не пил" },
  { drinks: 2, label: "1–2 бокала" },
  { drinks: 4, label: "3–5" },
  { drinks: 6, label: "бутылка" },
  { drinks: 9, label: "больше" },
];

const CLS_LABEL: Record<AlcoholClass, string> = {
  похоже: "похоже на алкоголь",
  возможно: "возможно",
  норма: "норма",
  "после нагрузки": "после тяжёлой тренировки",
  "после вечерней тренировки": "после вечерней тренировки",
  держится: "держится несколько ночей",
  "мало данных": "мало данных",
};

const FILTERS = [
  { key: "all", label: "Все" },
  { key: "похоже", label: "Похоже" },
  { key: "возможно", label: "Возможно" },
  { key: "logged", label: "Отмеченные" },
  { key: "excluded", label: "Исключённые" },
] as const;

const PAGE = 30;

function scoreClass(score: number | null): string {
  if (score == null) return "s-none";
  return score >= 60 ? "s-bad" : score >= 40 ? "s-warn" : "s-good";
}

function dayLong(iso: string): string {
  return new Date(`${iso}T12:00:00`).toLocaleDateString("ru-RU", { day: "numeric", month: "short", year: "numeric" });
}

function signed(v: number | null | undefined, unit = ""): string {
  if (v == null) return "—";
  return `${v > 0 ? "+" : ""}${v.toLocaleString("ru-RU", { maximumFractionDigits: 1 })}${unit ? ` ${unit}` : ""}`;
}

function doseLabel(drinks: number | null): string | null {
  if (drinks == null) return null;
  return DOSES.find((d) => d.drinks === drinks)?.label ?? `${drinks} порц.`;
}

function DoseButtons({ date, value }: { date: string; value: number | null }) {
  const qc = useQueryClient();
  const mark = useMutation({
    mutationFn: (drinks: number | null) => api.alcoholMark(date, drinks),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["alcohol"] }),
  });
  return (
    <div className="dose-btns" role="group" aria-label={`Сколько выпито вечером перед ${dayLong(date)}`}>
      {DOSES.map((d) => (
        <button
          key={d.drinks}
          type="button"
          className={value === d.drinks ? "active" : ""}
          aria-pressed={value === d.drinks}
          disabled={mark.isPending}
          onClick={() => mark.mutate(value === d.drinks ? null : d.drinks)}
        >
          {d.label}
        </button>
      ))}
    </div>
  );
}

function NightRow({ n }: { n: AlcoholNight }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={`night ${n.drinks != null && n.drinks > 0 ? "logged" : ""}`}>
      <div className="night-main">
        <div className="night-date">
          <strong>{dayLong(n.date)}</strong>
          <span className="muted small">вечер: {n.evening}</span>
        </div>
        <div className={`night-score ${scoreClass(n.score)}`}>
          <span className="night-num">{n.score ?? "—"}</span>
          <span className="meter thin" aria-hidden>
            <span className={`meter-fill ${scoreClass(n.score)}`} style={{ width: `${n.score ?? 0}%`, display: "block" }} />
          </span>
          <span className="muted small">
            {CLS_LABEL[n.cls]}
            {n.method === "грубо" && (
              <span className="method-tag" title="Поминутных данных за эту ночь у Garmin нет — оценка по итогам ночи">
                грубо
              </span>
            )}
          </span>
        </div>
        <div className="night-deltas small">
          {n.method === "грубо" ? (
            <>
              <span>HRV за ночь {signed(n.hrv_night_d, "мс")}</span>
              <span>пульс покоя {signed(n.resting_hr_d, "уд/мин")}</span>
            </>
          ) : (
            <>
              <span>пульс {signed(n.early_hr_d, "уд/мин")}</span>
              <span>HRV {signed(n.early_hrv_d, "мс")}</span>
            </>
          )}
          <button type="button" className="link-btn small" onClick={() => setOpen(!open)} aria-expanded={open}>
            {open ? "скрыть" : "почему"}
          </button>
        </div>
        <DoseButtons date={n.date} value={n.drinks} />
      </div>
      {open && n.parts && (
        <ul className="night-parts small">
          {n.parts.map((p) => (
            <li key={p.key}>
              {p.label}: {p.value.toLocaleString("ru-RU", { maximumFractionDigits: 1 })} {p.unit} при норме {p.base.toLocaleString("ru-RU")} ({signed(p.delta)}) —{" "}
              <strong>
                {p.points.toLocaleString("ru-RU", { maximumFractionDigits: 0 })} из {p.max}
              </strong>
            </li>
          ))}
          {n.hrv_night != null && (
            <li className="muted">
              За всю ночь: HRV {n.hrv_night} мс, пульс покоя {n.resting_hr ?? "—"}.
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

function EffectRow({ label, k, unit, e }: { label: string; k: keyof AlcoholEffect; unit: string; e: { drank: AlcoholEffect; normal: AlcoholEffect } }) {
  return (
    <tr>
      <td>{label}</td>
      <td className="num">{signed(e.drank[k] as number | null, unit)}</td>
      <td className="num muted">{signed(e.normal[k] as number | null, unit)}</td>
    </tr>
  );
}

export default function AlcoholPage() {
  const p = usePalette();
  const ax = axisProps(p);
  const tt = tooltipProps(p);
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["alcohol"],
    queryFn: api.alcohol,
    refetchInterval: (query) => (query.state.data?.backfill.running ? 5000 : false),
  });
  const backfill = useMutation({ mutationFn: api.alcoholBackfill, onSuccess: () => qc.invalidateQueries({ queryKey: ["alcohol"] }) });
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["key"]>("all");
  const [shown, setShown] = useState(PAGE);
  const [otherDate, setOtherDate] = useState("");
  const a = q.data;

  const nights = (a?.nights ?? []).filter((n) =>
    filter === "all"
      ? true
      : filter === "logged"
        ? n.drinks != null
        : filter === "excluded"
          ? n.cls === "после нагрузки" || n.cls === "после вечерней тренировки" || n.cls === "держится"
          : n.cls === filter,
  );
  const other = otherDate ? (a?.nights.find((n) => n.date === otherDate) ?? null) : null;

  return (
    <>
      <div className="toolbar">
        <h1>Алкоголь</h1>
      </div>
      {q.isError && <div className="banner error">{(q.error as Error).message}</div>}
      {!a ? (
        <p className="muted">Загрузка…</p>
      ) : (
        <>
          <section className="card alc-intro">
            <p>
              Алкоголь сильнее всего меняет первые часы сна: пульс выше, HRV ниже. Каждая ночь сравнивается с вашей нормой за 28 дней, балл ≥ {a.thresholds.likely} — «похоже на
              алкоголь», {a.thresholds.possible}–{a.thresholds.likely - 1} — «возможно». Ночи после тяжёлой тренировки и серии из 3+ плохих ночей (болезнь, стресс) не считаются. Отметки
              «сколько выпил» точнее формулы: по ним видна ваша личная реакция и как часто формула ошибается.
            </p>
            <p className="small">
              <strong>Точно</strong> — по первым 3 ч сна; поминутные данные Garmin отдаёт только с 01.08.2026 ({a.totals.precise} ноч.). <strong>Грубо</strong> — по итогам ночи
              (HRV за ночь, пульс покоя, стресс во сне, Body Battery) для более ранних ночей ({a.totals.coarse} ноч.).
              {a.coarse_check.r != null &&
                ` На ночах, где есть обе оценки (${a.coarse_check.n}), они согласуются: r = ${a.coarse_check.r.toLocaleString("ru-RU")}, грубая узнаёт ${a.coarse_check.likely_caught}% ночей «похоже» по точной, ложных тревог ${a.coarse_check.false_alarm}%.`}{" "}
              Но без поминутных данных вечерняя тренировка выглядит как алкоголь, поэтому грубые ночи после вечерней тренировки не считаются ({a.totals.after_evening}), а до
              18.09.2025 (у часов ещё не было ночного HRV) грубая оценка ставит не выше «возможно» — пульс покоя, стресс и Body Battery сами по себе алкоголь от нагрузки не
              отличают.
            </p>
            <div className="row space alc-coverage">
              <span className="muted small">
                {a.totals.scored > 0
                  ? `Оценено ночей: ${a.totals.scored} — точно ${a.totals.precise}${a.coverage.from ? ` (${dayLong(a.coverage.from)} — ${dayLong(a.coverage.to!)})` : ""}, грубо ${a.totals.coarse}.`
                  : "Оценённых ночей ещё нет."}
                {a.coverage.missing > 0 && !a.backfill.running && ` Не загружено ночей: ${a.coverage.missing}.`}
              </span>
              {a.backfill.running ? (
                <span className="small">
                  Загружаю ночи из Garmin: {a.backfill.done} из {a.backfill.total}…
                </span>
              ) : (
                a.coverage.missing > 0 && (
                  <button type="button" className="btn" disabled={backfill.isPending} onClick={() => backfill.mutate()}>
                    Загрузить историю ночей
                  </button>
                )
              )}
            </div>
            {a.coverage.missing > 0 && !a.backfill.running && (
              <p className="muted small">
                По запросу в секунду: около {Math.max(1, Math.round(a.coverage.missing / 60))} мин. Синк по расписанию между порциями продолжает работать.
              </p>
            )}
            {a.backfill.message && !a.backfill.running && <p className="muted small">Последняя загрузка: {a.backfill.message}.</p>}
            {backfill.isError && <div className="banner error small">{(backfill.error as Error).message}</div>}
          </section>

          <div className="stats">
            {[
              [String(a.totals.drank), `ночей после алкоголя из ${a.totals.scored}`],
              [String(a.totals.last_90), "за последние 90 дней"],
              [signed(a.effect.drank.early_hr_d), "уд/мин — пульс первых 3 ч сна"],
              [signed(a.effect.drank.early_hrv_d), "мс — HRV первых 3 ч сна"],
              [a.recovery.next_night_ok != null ? `${a.recovery.next_night_ok}%` : "—", "восстановились к следующей ночи"],
            ].map(([value, label]) => (
              <div key={label} className="card stat">
                <div className="stat-value">{value}</div>
                <div className="stat-label">{label}</div>
              </div>
            ))}
          </div>

          <div className="charts">
            <ZoomCard
              title="Ночи после алкоголя по месяцам"
              note="По отметкам, а где их нет — ночи «похоже на алкоголь»."
              data={a.monthly}
              xKey="month"
              empty={!a.monthly.length}
            >
              {(rows, h, sel) => (
                <ResponsiveContainer width="100%" height={H}>
                  <BarChart data={rows} margin={MARGIN} {...h}>
                    <CartesianGrid stroke={p.grid} vertical={false} />
                    <XAxis dataKey="month" tickFormatter={(m) => tickMonth(`${m}-15`)} minTickGap={30} {...ax} />
                    <YAxis allowDecimals={false} {...ax} />
                    <Tooltip
                      {...tt}
                      cursor={{ fill: p.band }}
                      labelFormatter={(m) => tickMonth(`${m}-15`)}
                      formatter={(v, _n, item) => [`${v} из ${(item.payload as { nights: number }).nights} ночей`, "После алкоголя"]}
                    />
                    <Bar dataKey="count" fill={p.ink} radius={[4, 4, 0, 0]} isAnimationActive={false} />
                    {sel}
                  </BarChart>
                </ResponsiveContainer>
              )}
            </ZoomCard>

            <ChartCard title="По вечерам недели" note="Вечер перед ночью: «пятница» — ночь с пятницы на субботу." empty={!a.totals.drank}>
              <ResponsiveContainer width="100%" height={H}>
                <BarChart data={a.weekday} margin={MARGIN}>
                  <CartesianGrid stroke={p.grid} vertical={false} />
                  <XAxis dataKey="evening" tickFormatter={(d: string) => DAYS_SHORT[WEEKDAYS.indexOf(d)] ?? d} {...ax} />
                  <YAxis allowDecimals={false} {...ax} />
                  <Tooltip
                    {...tt}
                    cursor={{ fill: p.band }}
                    labelFormatter={(d) => `вечер: ${d}`}
                    formatter={(v, _n, item) => [`${v} из ${(item.payload as { nights: number }).nights} ночей`, "После алкоголя"]}
                  />
                  <Bar dataKey="count" fill={p.ink} radius={[4, 4, 0, 0]} isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>
          </div>

          <div className="alc-tables">
            <section className="card">
              <h2 className="card-title">Насколько меняется ночь</h2>
              <p className="muted small">Отклонение от вашей нормы за 28 дней, в среднем.</p>
              <table className="compact">
                <thead>
                  <tr>
                    <th />
                    <th className="num">после алкоголя · {a.effect.drank.n}</th>
                    <th className="num">обычные · {a.effect.normal.n}</th>
                  </tr>
                </thead>
                <tbody>
                  <EffectRow label="Пульс первых 3 ч" k="early_hr_d" unit="уд/мин" e={a.effect} />
                  <EffectRow label="HRV первых 3 ч" k="early_hrv_d" unit="мс" e={a.effect} />
                  <EffectRow label="Body Battery за ночь" k="bb_change_d" unit="" e={a.effect} />
                  <EffectRow label="Стресс во сне" k="sleep_stress_d" unit="" e={a.effect} />
                  <EffectRow label="HRV за всю ночь" k="hrv_night_d" unit="мс" e={a.effect} />
                  <EffectRow label="Пульс покоя" k="resting_hr_d" unit="уд/мин" e={a.effect} />
                </tbody>
              </table>
              <p className="muted small">
                Для сравнения, Pietilä et al. 2018 (4098 человек): после большой дозы (больше 0,75 г/кг, около 7 порций) пульс в первые 3 ч сна +8,7 уд/мин, RMSSD −12,9 мс; после
                средней — +4,0 и −5,7.
                {a.recovery.avg_nights != null && ` У вас показатели возвращаются в норму в среднем за ${a.recovery.avg_nights.toLocaleString("ru-RU")} ноч.`}
              </p>
            </section>

            <section className="card">
              <h2 className="card-title">По вашим отметкам</h2>
              {a.check.labeled_yes + a.check.labeled_no === 0 ? (
                <p className="muted small">
                  Отметок пока нет. Отметьте несколько ночей ниже — и с алкоголем, и без: появится ваша реакция на дозу и точность формулы.
                </p>
              ) : (
                <>
                  <table className="compact">
                    <thead>
                      <tr>
                        <th>Порций</th>
                        <th className="num">ночей</th>
                        <th className="num">пульс</th>
                        <th className="num">HRV</th>
                        <th className="num">балл</th>
                      </tr>
                    </thead>
                    <tbody>
                      {a.by_dose.map((d) => (
                        <tr key={d.dose}>
                          <td>{d.dose}</td>
                          <td className="num">{d.n}</td>
                          <td className="num">{signed(d.early_hr_d)}</td>
                          <td className="num">{signed(d.early_hrv_d)}</td>
                          <td className="num">{d.avg_score ?? "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="muted small">
                    {a.check.caught != null && `Формула узнала ${a.check.caught}% отмеченных ночей с алкоголем (из ${a.check.labeled_yes}). `}
                    {a.check.false_alarm != null && `Ложных тревог в ночи без алкоголя: ${a.check.false_alarm}% (из ${a.check.labeled_no}).`}
                  </p>
                </>
              )}
              <h3 className="small-head">По годам</h3>
              <table className="compact">
                <thead>
                  <tr>
                    <th>Год</th>
                    <th className="num">ночей · точно / грубо</th>
                    <th className="num">после алкоголя</th>
                    <th className="num">возможно</th>
                  </tr>
                </thead>
                <tbody>
                  {a.yearly.map((y) => (
                    <tr key={y.year}>
                      <td>{y.year}</td>
                      <td className="num">
                        {y.precise ?? 0} / {y.coarse ?? 0}
                      </td>
                      <td className="num">{y.drank ?? 0}</td>
                      <td className="num">{y.possible ?? 0}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          </div>

          <section>
            <div className="toolbar">
              <h2>Ночи</h2>
              <div className="seg" role="group" aria-label="Какие ночи показать">
                {FILTERS.map((f) => (
                  <button
                    key={f.key}
                    type="button"
                    className={filter === f.key ? "active" : ""}
                    aria-pressed={filter === f.key}
                    onClick={() => {
                      setFilter(f.key);
                      setShown(PAGE);
                    }}
                  >
                    {f.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="card alc-other">
              <label className="small">
                Отметить другую ночь (утро после):{" "}
                <input type="date" value={otherDate} max={a.coverage.to ?? undefined} onChange={(e) => setOtherDate(e.target.value)} />
              </label>
              {otherDate && (other ? <NightRow n={other} /> : <DoseButtons date={otherDate} value={null} />)}
            </div>

            {nights.length === 0 ? (
              <p className="muted">Таких ночей нет.</p>
            ) : (
              <div className="nights">
                {nights.slice(0, shown).map((n) => (
                  <NightRow key={n.date} n={n} />
                ))}
              </div>
            )}
            {nights.length > shown && (
              <button type="button" className="btn ghost" onClick={() => setShown(shown + PAGE)}>
                Показать ещё ({nights.length - shown})
              </button>
            )}
          </section>
        </>
      )}
    </>
  );
}
