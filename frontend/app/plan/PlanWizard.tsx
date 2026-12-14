"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type CoachCard, type CoachKey, type DistanceKey, type GoalOption, type PlanPreview, type PlanSpec } from "@/lib/api";
import { DAYS_SHORT, date as fmtDate, hmsFromSec, pace } from "@/lib/format";

const DISTANCES: { key: DistanceKey; label: string; hint: string }[] = [
  { key: "hm", label: "Полумарафон", hint: "21,1 км" },
  { key: "m", label: "Марафон", hint: "42,2 км" },
  { key: "10k", label: "10 км", hint: "" },
  { key: "5k", label: "5 км", hint: "" },
];

const SHORT = new Set<DistanceKey>(["5k", "10k"]);

/** Время забега: для 5/10 км «25:30» — минуты и секунды, для остальных «2:05» или «2:05:00» — часы. */
function parseGoal(text: string, d: DistanceKey): number | null {
  const parts = text.trim().split(":").map(Number);
  if (!text.trim() || parts.some((p) => Number.isNaN(p) || p < 0) || parts.length > 3) return null;
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
  if (parts.length === 2) return SHORT.has(d) ? parts[0] * 60 + parts[1] : parts[0] * 3600 + parts[1] * 60;
  return SHORT.has(d) ? parts[0] * 60 : parts[0] * 3600;
}

const fmtGoal = (s: number | null, d: DistanceKey) =>
  s == null ? "без цели" : SHORT.has(d) && s < 3600 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : hmsFromSec(s);

function Option({ o, d, selected, onSelect }: { o: GoalOption; d: DistanceKey; selected: boolean; onSelect: () => void }) {
  return (
    <button type="button" className={`choice ${selected ? "selected" : ""} ${o.ok ? "" : "bad"}`} aria-pressed={selected} onClick={onSelect}>
      <span className="choice-title">{o.label}</span>
      <span className="choice-main">{fmtGoal(o.goal_time_s, d)}</span>
      <span className="small">{o.pace_s_per_km ? pace(o.pace_s_per_km) : "темп — по самочувствию"}</span>
      <span className="small muted">
        старт {fmtDate(o.race_date)} · {o.weeks} нед.
        {o.peak_km ? ` · пик ${o.peak_km} км/нед` : ""}
      </span>
      {o.warnings.length > 0 && <span className="small warn-text">{o.warnings.length === 1 ? "есть предупреждение" : `предупреждений: ${o.warnings.length}`}</span>}
    </button>
  );
}

const PHASE_RU: Record<string, string> = { base: "база", build: "развитие", specific: "спецподготовка", taper: "подводка" };

/** Карточка выбора тренера: имя, одна строка о методе и итог его плана для выбранной цели. */
function CoachChoice({ c, selected, onSelect }: { c: CoachCard; selected: boolean; onSelect: () => void }) {
  return (
    <button type="button" className={`choice coach-choice ${selected ? "selected" : ""} ${c.ok ? "" : "bad"}`} aria-pressed={selected} onClick={onSelect}>
      <span className="choice-main">{c.name}</span>
      <span className="small">{c.tagline}</span>
      <span className="coach-tags">
        {c.tags.map((t) => (
          <span key={t} className="coach-tag">
            {t}
          </span>
        ))}
      </span>
      {c.plan && (
        <span className="small muted">
          старт {fmtDate(c.plan.race_date)} · {c.plan.weeks} нед. · пик {c.plan.reached_km} км/нед
        </span>
      )}
      {c.warnings.length > 0 && <span className="small warn-text">{c.warnings.length === 1 ? "есть предупреждение" : `предупреждений: ${c.warnings.length}`}</span>}
    </button>
  );
}

/** Подробно о тренере: метод, тренировки, отчёт, корректировки, итог плана и пример недели на данных атлета. */
function CoachDetails({ c }: { c: CoachCard }) {
  const p = c.plan;
  const w = c.sample_week;
  return (
    <article className="coach-details">
      <h3>{c.name}</h3>
      <dl>
        <dt>Метод</dt>
        <dd>{c.method}</dd>
        <dt>Тренировки</dt>
        <dd>{c.workouts}</dd>
        <dt>Отчёт</dt>
        <dd>{c.report}</dd>
        <dt>Корректировки</dt>
        <dd>{c.adjust}</dd>
        <dt>Кому подходит</dt>
        <dd>{c.fits}</dd>
      </dl>
      {p && (
        <p className="small">
          <strong>Ваш план у этого тренера:</strong> {p.weeks} нед., старт {fmtDate(p.race_date)}, пик {p.reached_km} км/нед, самая длинная {p.long_max_km} км, интенсивных за
          план {p.hard_total}, лёгкого {Math.round(p.easy_share * 100)}% времени
          {p.strength_per_week > 0 ? `, силовых ${p.strength_per_week} в неделю` : ""}
          {p.cross_per_week > 0 ? `, велосипед ${p.cross_per_week} в неделю` : ""}.
        </p>
      )}
      {w && (
        <>
          <p className="small muted">
            Пример — неделя {w.n} ({PHASE_RU[w.phase] ?? w.phase}), {w.km} км бега:
          </p>
          <table className="coach-week small">
            <tbody>
              {w.workouts.map((x, k) => (
                <tr key={k} className={x.hard ? "hard" : ""}>
                  <td className="muted">{DAYS_SHORT[x.weekday]}</td>
                  <td>
                    {x.title}
                    <div className="muted">{x.description}</div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {c.warnings.length > 0 && (
        <ul className="small warn-text">
          {c.warnings.map((t) => (
            <li key={t}>{t}</li>
          ))}
        </ul>
      )}
    </article>
  );
}

export function PlanWizard({ onPreview, onCancel }: { onPreview: (spec: PlanSpec, p: PlanPreview) => void; onCancel: () => void }) {
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [coach, setCoach] = useState<CoachKey | null>(null);
  const [compare, setCompare] = useState<CoachKey | "">("");
  const [distance, setDistance] = useState<DistanceKey>("m");
  const [when, setWhen] = useState<"asap" | "date">("asap");
  const [raceDate, setRaceDate] = useState("");
  const [start, setStart] = useState("");
  const [raceName, setRaceName] = useState("");
  const [customText, setCustomText] = useState("");
  const [custom, setCustom] = useState<number | null>(null);
  const [chosen, setChosen] = useState<GoalOption["key"]>("forecast");

  const fixedDate = when === "date" && raceDate ? raceDate : null;
  const opts = useQuery({
    queryKey: ["plan-options", distance, fixedDate, start, custom],
    queryFn: () => api.planOptions({ distance, race_date: fixedDate, start: start || null, goal_time_s: custom }),
    enabled: step === 2,
  });
  const preview = useMutation({ mutationFn: (spec: PlanSpec) => api.planPreview(spec), onSuccess: (p, spec) => onPreview(spec, p) });

  const data = opts.data;
  const options = data?.options ?? [];
  const selected = options.find((o) => o.key === chosen) ?? options.find((o) => o.key === "forecast") ?? options[0];
  const goalSpec: PlanSpec | null = selected ? { distance, goal_time_s: selected.goal_time_s, race_date: fixedDate, start: start || null, race_name: raceName } : null;
  const coaches = useQuery({
    queryKey: ["plan-coaches", goalSpec],
    queryFn: () => api.planCoaches(goalSpec as PlanSpec),
    enabled: step === 3 && goalSpec != null,
  });
  const customSec = parseGoal(customText, distance);
  const customBad = customText.trim() !== "" && (customSec == null || customSec < 600 || customSec > 8 * 3600);

  if (step === 1) {
    return (
      <section className="card wizard">
        <h2 className="card-title">Новый план · шаг 1 из 3: цель</h2>
        <div className="field">
          <span>К чему готовимся</span>
          <div className="choices">
            {DISTANCES.map((d) => (
              <button key={d.key} type="button" className={`choice ${distance === d.key ? "selected" : ""}`} aria-pressed={distance === d.key} onClick={() => setDistance(d.key)}>
                <span className="choice-main">{d.label}</span>
                {d.hint && <span className="small muted">{d.hint}</span>}
              </button>
            ))}
          </div>
        </div>
        <div className="field">
          <span>Когда забег</span>
          <div className="seg">
            <button type="button" className={when === "asap" ? "active" : ""} onClick={() => setWhen("asap")}>
              Как можно раньше без перегрузки
            </button>
            <button type="button" className={when === "date" ? "active" : ""} onClick={() => setWhen("date")}>
              К конкретной дате
            </button>
          </div>
          {when === "date" && (
            <label className="inline">
              Дата забега <input type="date" value={raceDate} onChange={(e) => setRaceDate(e.target.value)} />
            </label>
          )}
          <span className="muted small">
            {when === "asap" ? "Тренер сам посчитает, к какой дате объём и длинная пробежка дорастут без скачков." : "Если времени мало, тренер предупредит и покажет, сколько нужно."}
          </span>
        </div>
        <div className="wizard-row">
          <label>
            Начать не раньше
            <input type="date" value={start} onChange={(e) => setStart(e.target.value)} />
            <span className="muted small">Например, после текущего плана Garmin. Пусто — с ближайшего понедельника (или из настроек).</span>
          </label>
          <label>
            Название забега (необязательно)
            <input value={raceName} onChange={(e) => setRaceName(e.target.value)} placeholder="Например, Berlin" />
          </label>
        </div>
        <div className="row">
          <button className="btn" disabled={when === "date" && !raceDate} onClick={() => setStep(2)}>
            Дальше: прогноз и время
          </button>
          <button className="btn ghost" onClick={onCancel}>
            Отмена
          </button>
        </div>
      </section>
    );
  }

  if (step === 3) {
    const list = coaches.data?.coaches ?? [];
    const current = coach ?? coaches.data?.current ?? "classic";
    const card = list.find((c) => c.key === current);
    const other = compare ? list.find((c) => c.key === compare && c.key !== current) : undefined;
    return (
      <section className="card wizard">
        <h2 className="card-title">Новый план · шаг 3 из 3: тренер</h2>
        <p className="muted small">
          Цель у всех одна — {fmtGoal(selected?.goal_time_s ?? null, distance)}, отличается метод. Каждый тренер уже расписал план на ваших данных: ниже его итог и пример недели.
          Тренера можно сменить в любой момент.
        </p>
        {coaches.isError && <div className="banner error">{(coaches.error as Error).message}</div>}
        {coaches.isLoading && <p className="muted">Тренеры считают планы…</p>}
        {list.length > 0 && (
          <>
            <div className="choices">
              {list.map((c) => (
                <CoachChoice key={c.key} c={c} selected={c.key === current} onSelect={() => setCoach(c.key)} />
              ))}
            </div>
            <label className="inline">
              Сравнить с
              <select value={compare} onChange={(e) => setCompare(e.target.value as CoachKey | "")}>
                <option value="">—</option>
                {list
                  .filter((c) => c.key !== current)
                  .map((c) => (
                    <option key={c.key} value={c.key}>
                      {c.name}
                    </option>
                  ))}
              </select>
            </label>
            <div className={`coach-compare ${other ? "two" : ""}`}>
              {card && <CoachDetails c={card} />}
              {other && <CoachDetails c={other} />}
            </div>
          </>
        )}
        {preview.isError && <div className="banner error">{(preview.error as Error).message}</div>}
        <div className="row">
          <button
            className="btn"
            disabled={!card?.ok || !goalSpec || preview.isPending}
            onClick={() => goalSpec && preview.mutate({ ...goalSpec, coach: current })}
          >
            {preview.isPending ? "Расписываю…" : `Расписать план · ${card?.name ?? ""}`}
          </button>
          <button className="btn ghost" onClick={() => setStep(2)}>
            Назад
          </button>
          <button className="btn ghost" onClick={onCancel}>
            Отмена
          </button>
        </div>
      </section>
    );
  }

  const f = data?.form;
  return (
    <section className="card wizard">
      <h2 className="card-title">Новый план · шаг 2 из 3: за какое время бежим</h2>
      {opts.isError && <div className="banner error">{(opts.error as Error).message}</div>}
      {opts.isLoading && <p className="muted">Считаю варианты…</p>}
      {data && f && (
        <>
          <div className="wizard-form small">
            <div>
              <strong>Сейчас по данным часов:</strong> {f.weekly_km_4w} км в неделю ({f.runs_per_week_4w} пробежки), средний темп {pace(f.avg_pace_s)}, лёгкий —{" "}
              {pace(f.easy_pace_s)} при пульсе {f.easy_hr.join("–")}, самая длинная за 8 недель — {f.longest_run_km_8w} км
              {f.vo2max ? `, VO2max ${f.vo2max}` : ""}.
            </div>
            <div>
              <strong>Прогноз часов на {data.distance_name.toLowerCase()}:</strong>{" "}
              {data.prediction_s ? `${fmtGoal(data.prediction_s, distance)} (${pace(data.prediction_pace_s_per_km)})` : "нет — Garmin его не посчитал"}.
            </div>
            {data.start_note && (
              <div>
                <strong>Начало плана — {fmtDate(data.start).replace(/ г\.$/, "")}</strong>: {data.start_note}
              </div>
            )}
            <div className="muted">
              Дни бега: {data.run_days.map((d) => DAYS_SHORT[d]).join(", ")}, длинная — {DAYS_SHORT[data.long_run_day]} (по вашей истории тренировок; изменить — в настройках).
            </div>
          </div>
          <div className="choices">
            {options.map((o) => (
              <Option key={o.key} o={o} d={distance} selected={selected?.key === o.key} onSelect={() => setChosen(o.key)} />
            ))}
          </div>
          <label className="inline">
            Своё время
            <input
              value={customText}
              onChange={(e) => setCustomText(e.target.value)}
              placeholder={SHORT.has(distance) ? "мм:сс, например 24:30" : "ч:мм, например 2:00"}
              aria-invalid={customBad}
            />
            <button
              type="button"
              className="btn ghost"
              disabled={customSec == null || customBad}
              onClick={() => {
                setCustom(customSec);
                setChosen("custom");
              }}
            >
              Посчитать
            </button>
          </label>
          {customBad && <span className="field-error">Формат {SHORT.has(distance) ? "мм:сс" : "ч:мм или ч:мм:сс"}</span>}
          {selected && (
            <div className="small">
              {selected.note && <p>{selected.note}</p>}
              {selected.warnings.length > 0 && (
                <ul className="warn-text">
                  {selected.warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <div className="row">
            <button className="btn" disabled={!selected?.ok} onClick={() => setStep(3)}>
              Дальше: тренер
            </button>
            <button className="btn ghost" onClick={() => setStep(1)}>
              Назад
            </button>
            <button className="btn ghost" onClick={onCancel}>
              Отмена
            </button>
          </div>
        </>
      )}
    </section>
  );
}
