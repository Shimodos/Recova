"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { GarminWorkoutCard } from "@/components/GarminItem";
import { SyncPanel } from "@/components/SyncPanel";
import { api, type Component, type Proposal, type ProposalChange, type Readiness, type Today } from "@/lib/api";
import { DAYS_SHORT, STATUS_LABELS, date, dateTime, sportLabel } from "@/lib/format";

/** «12 дек.» — короткая дата дня без года. */
function dayShort(iso: string): string {
  return new Date(`${iso}T12:00:00`).toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
}

function weekday(iso: string): string {
  return DAYS_SHORT[(new Date(`${iso}T12:00:00`).getDay() + 6) % 7];
}

/** Полоса из 7 дней: индекс готовности по дням, клик выбирает день. */
function DayStrip({ days, selected, onSelect, today }: { days: Readiness[]; selected: string; onSelect: (d: string) => void; today: string }) {
  return (
    <div className="day-strip" role="group" aria-label="Готовность по дням">
      {days.map((d) => (
        <button
          key={d.date}
          type="button"
          className={`day-cell ${scoreClass(d.index)} ${d.date === selected ? "active" : ""}`}
          aria-pressed={d.date === selected}
          onClick={() => onSelect(d.date)}
        >
          <span className="day-name">{d.date === today ? "сегодня" : weekday(d.date)}</span>
          <span className="day-date">{dayShort(d.date)}</span>
          <span className="day-score">{d.index ?? "—"}</span>
          <span className="day-bar" aria-hidden>
            <span style={{ width: `${d.index ?? 0}%` }} />
          </span>
        </button>
      ))}
    </div>
  );
}

function scoreClass(score: number | null): string {
  if (score == null) return "s-none";
  return score >= 75 ? "s-good" : score >= 55 ? "s-ok" : score >= 40 ? "s-warn" : "s-bad";
}

/** Циферблат готовности: дуга по кругу — доля от 100, цвет — статус. */
function Gauge({ value }: { value: number | null }) {
  const R = 96;
  const C = 2 * Math.PI * R;
  const pct = value == null ? 0 : Math.max(0, Math.min(100, value)) / 100;
  return (
    <div className={`gauge ${scoreClass(value)}`} role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={value ?? undefined} aria-label="Готовность">
      <svg viewBox="0 0 210 210" aria-hidden>
        {pct > 0 && <circle cx="105" cy="105" r={R} fill="none" stroke="var(--st)" strokeWidth="6" strokeLinecap="round" strokeDasharray={`${C * pct} ${C}`} />}
      </svg>
      <div className="gauge-face">
        <div className="hero-number">{value ?? "—"}</div>
        <div className="eyebrow">из 100</div>
      </div>
    </div>
  );
}

function ComponentRow({ c }: { c: Component }) {
  return (
    <div className="comp">
      <div className="comp-head">
        <span className="comp-label">
          {c.label} <span className="muted small">· вес {Math.round(c.weight * 100)}%</span>
        </span>
        <span className="comp-value">{c.value}</span>
        <span className={`comp-score ${scoreClass(c.score)}`}>{c.score ?? "—"}</span>
      </div>
      <div className="meter" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={c.score ?? undefined} aria-label={c.label}>
        <div className={`meter-fill ${scoreClass(c.score)}`} style={{ width: `${c.score ?? 0}%` }} />
      </div>
      <div className="muted small">{c.explanation}</div>
    </div>
  );
}

const SOURCE_RU: Record<string, string> = { rule: "Правило тренера", mcp: "Предложил Claude", llm: "Предложил ИИ", manual: "Вручную" };

/** Одно изменение: «чт 16 · Темповый 8 км → Лёгкий бег 6,5 км». Свободное (от Claude) — как есть. */
function ChangeLine({ ch }: { ch: ProposalChange }) {
  if (ch.from && ch.to) {
    return (
      <li>
        {ch.date && <span className="muted">{weekday(ch.date)} {dayShort(ch.date)} · </span>}
        {ch.from} <span aria-hidden>→</span>
        <span className="sr-only">заменить на</span> <strong>{ch.to}</strong>
      </li>
    );
  }
  return <li>{Object.entries(ch).map(([k, v]) => `${k}: ${String(v)}`).join(" · ")}</li>;
}

function ProposalCard({ p }: { p: Proposal }) {
  const qc = useQueryClient();
  const decide = useMutation({
    mutationFn: (d: "accept" | "reject") => api.decide(p.id, d),
    onSuccess: () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "status" }), // и «Сегодня», и «План»
  });
  const exact = p.changes.length > 0 && p.changes.every((ch) => ch.workout_id != null);
  return (
    <div className="card proposal">
      <div className="muted small">
        {SOURCE_RU[p.source] ?? p.source} · {dateTime(p.created_at)}
      </div>
      <p>{p.reason}</p>
      <ul className="small changes">
        {p.changes.map((ch, i) => (
          <ChangeLine key={i} ch={ch} />
        ))}
      </ul>
      <div className="row">
        <button className="btn" disabled={decide.isPending} onClick={() => decide.mutate("accept")}>
          {exact ? "Принять и изменить план" : "Принять к сведению"}
        </button>
        <button className="btn ghost" disabled={decide.isPending} onClick={() => decide.mutate("reject")}>
          Отклонить
        </button>
      </div>
      {decide.isError && <div className="banner error">{(decide.error as Error).message}</div>}
    </div>
  );
}

/** Применённые за последние дни: что поменялось и кнопка «Вернуть как было». */
function AppliedCard({ p }: { p: Proposal }) {
  const qc = useQueryClient();
  const undo = useMutation({
    mutationFn: () => api.undoAdjustment(p.id),
    onSuccess: () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "status" }),
  });
  return (
    <div className={`card proposal done ${p.status}`}>
      <div className="muted small">
        {p.status === "undone" ? "Отменено" : "Применено"}
        {p.decided_at ? ` · ${dateTime(p.decided_at)}` : ""} · {SOURCE_RU[p.source] ?? p.source}
      </div>
      <ul className="small changes">
        {p.changes.map((ch, i) => (
          <ChangeLine key={i} ch={ch} />
        ))}
      </ul>
      {p.status === "applied" && (
        <button className="btn ghost" disabled={undo.isPending} onClick={() => undo.mutate()}>
          Вернуть как было
        </button>
      )}
      {undo.isError && <div className="banner error">{(undo.error as Error).message}</div>}
    </div>
  );
}

const PAIN_PLACES = ["колено", "ахилл", "стопа", "голень", "бедро", "спина"];

/** Утренний опрос: боль 0–10 и где. Ответ сразу проверяется правилами тренера. */
function WellnessCard({ t }: { t: Today }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [pain, setPain] = useState<number>(t.wellness?.pain ?? 0);
  const [place, setPlace] = useState(t.wellness?.location ?? "");
  const save = useMutation({
    mutationFn: () => api.saveWellness(pain, pain > 0 ? place || null : null),
    onSuccess: () => {
      setEditing(false);
      qc.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "status" });
    },
  });
  const w = t.wellness;
  const threshold = t.coach?.pain_threshold;
  if (w && !editing) {
    return (
      <section className="card wellness">
        <div className="row space">
          <span>
            <strong>Самочувствие сегодня:</strong> {w.pain === 0 ? "без боли" : `боль ${w.pain}/10${w.location ? ` · ${w.location}` : ""}`}
          </span>
          <button type="button" className="link-btn" onClick={() => setEditing(true)}>
            изменить
          </button>
        </div>
      </section>
    );
  }
  return (
    <section className="card wellness">
      <div className="wellness-q">
        <strong>Есть ли боль сегодня?</strong>
        <span className="muted small">
          0 — нет, 10 — очень сильная.{threshold != null && t.coach ? ` Тренер «${t.coach.name}» меняет бег при боли от ${threshold}.` : ""}
        </span>
      </div>
      <div className="pain-scale" role="radiogroup" aria-label="Боль от 0 до 10">
        {Array.from({ length: 11 }, (_, n) => (
          <button
            key={n}
            type="button"
            role="radio"
            aria-checked={pain === n}
            className={`pain-dot ${pain === n ? "active" : ""} ${threshold != null && n >= threshold ? "over" : ""}`}
            onClick={() => setPain(n)}
          >
            {n}
          </button>
        ))}
      </div>
      {pain > 0 && (
        <div className="pain-places">
          {PAIN_PLACES.map((p) => (
            <button key={p} type="button" className={`chip ${place === p ? "active" : ""}`} aria-pressed={place === p} onClick={() => setPlace(place === p ? "" : p)}>
              {p}
            </button>
          ))}
          <input value={PAIN_PLACES.includes(place) ? "" : place} onChange={(e) => setPlace(e.target.value)} placeholder="другое" aria-label="Где болит" />
        </div>
      )}
      <div className="row">
        <button className="btn" disabled={save.isPending} onClick={() => save.mutate()}>
          {save.isPending ? "Сохраняю…" : "Ответить"}
        </button>
        {editing && (
          <button className="btn ghost" onClick={() => setEditing(false)}>
            Отмена
          </button>
        )}
      </div>
      {save.isError && <div className="banner error">{(save.error as Error).message}</div>}
    </section>
  );
}

/** Отчёт тренера: в понедельник — итоги прошлой недели, в остальные дни — неделя на сегодня. */
function WeekCard({ w }: { w: NonNullable<Today["week"]> }) {
  const pct = w.planned_km_to_date ? Math.min(100, Math.round((w.actual_km / w.planned_km_to_date) * 100)) : 0;
  return (
    <section className="card week-card">
      <div className="row space">
        <h2 className="card-title">
          {w.finished ? "Итоги недели" : "Неделя на сегодня"} · {dayShort(w.start)}–{dayShort(w.end)}
        </h2>
        <span className="muted small">тренер «{w.coach.name}»</span>
      </div>
      <div className="meter" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label="Выполнение плана по км">
        <div className="meter-fill s-good" style={{ width: `${pct}%` }} />
      </div>
      <ul className="small week-lines">
        {[...w.lines, ...w.coach_lines].map((l) => (
          <li key={l}>{l}</li>
        ))}
      </ul>
      {w.next && <p className="small muted">{w.next}</p>}
    </section>
  );
}

function ProposalsSection({ t }: { t: Today }) {
  const qc = useQueryClient();
  const check = useMutation({
    mutationFn: api.reviewNow,
    onSuccess: () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "status" }),
  });
  const r = check.data;
  return (
    <section>
      <div className="toolbar">
        <h2>Корректировки</h2>
        <button className="btn ghost" disabled={check.isPending} onClick={() => check.mutate()}>
          {check.isPending ? "Проверяю…" : "Проверить сейчас"}
        </button>
      </div>
      <p className="muted small">
        Правила тренера проверяют день после утреннего синка и после ответа о самочувствии: боль, готовность, ACWR, пропуски.{" "}
        {t.adjust_mode === "auto" ? "Режим «автоматически»: изменения применяются сразу." : "Режим «только предлагать»: решаете вы."}
      </p>
      {r && r.proposed === 0 && t.proposals.length === 0 && <p className="small">Правила проверили: менять ничего не нужно.</p>}
      {t.proposals.length === 0 && !r && <p className="muted">Предложений нет.</p>}
      {t.llm.running && (
        <p className="small muted" role="status">
          <span className="spinner" aria-hidden /> ИИ разбирает день…
        </p>
      )}
      {!t.llm.running && t.llm.note && (
        <p className="small llm-note">
          <strong>ИИ{t.coach ? ` (тренер «${t.coach.name}»)` : ""}:</strong> {t.llm.note.reason}
          <span className="muted"> · {dateTime(t.llm.note.at)}</span>
        </p>
      )}
      {t.proposals.map((p) => (
        <ProposalCard key={p.id} p={p} />
      ))}
      {t.recent_adjustments.map((p) => (
        <AppliedCard key={p.id} p={p} />
      ))}
    </section>
  );
}

export default function TodayPage() {
  // пока идёт ИИ-разбор (в фоне, до минуты) — обновлять чаще, чтобы предложение появилось само
  const q = useQuery({ queryKey: ["today"], queryFn: api.today, refetchInterval: (query) => (query.state.data?.llm?.running ? 4000 : 5 * 60_000) });
  const t = q.data;
  const r = t?.readiness;
  const [mode, setMode] = useState<"today" | "week">("today");
  const [picked, setPicked] = useState<string | null>(null);
  const week = t?.readiness_week ?? [];
  // по умолчанию в «7 днях» — последний день, за который индекс посчитан
  const lastWithData = [...week].reverse().find((d) => d.index != null);
  const shown: Readiness | undefined =
    mode === "today" ? r : (week.find((d) => d.date === picked) ?? lastWithData ?? week[week.length - 1] ?? r);
  const showWeek = (d?: string) => {
    setMode("week");
    setPicked(d ?? null);
  };

  return (
    <>
      <SyncPanel />
      {q.isError && <div className="banner error">{(q.error as Error).message}</div>}
      {!t || !r || !shown ? (
        <p className="muted">Загрузка…</p>
      ) : (
        <>
          <div className="page-head">
            <div className="muted">{date(t.date)}</div>
            <h1>Сегодня</h1>
          </div>

          {t.coach && <WellnessCard key={t.wellness?.date ?? "none"} t={t} />}

          {t.next_race && (
            <section className="card race-card">
              <div>
                <div className="eyebrow">Ближайший забег</div>
                <div className="race-title">{t.next_race.title}</div>
                <div className="muted small">
                  {t.next_race.details?.distance_km ? `${t.next_race.details.distance_km} км · ` : ""}из календаря Garmin
                </div>
              </div>
              <div className="race-left">
                <div className="display race-count">{t.next_race.days_left === 0 ? "сегодня" : `${t.next_race.days_left} дн.`}</div>
                <div className="muted small">{t.next_race.days_left === 0 ? "удачи на старте" : "осталось"}</div>
              </div>
              <div className="race-when">
                <div>{date(t.next_race.date)}</div>
                {t.next_race.details?.start_time && (
                  <div className="muted small">
                    <span className="dot" />
                    старт {t.next_race.details.start_time}
                  </div>
                )}
              </div>
            </section>
          )}

          <div className="toolbar readiness-toolbar">
            <h2>Готовность</h2>
            <div className="seg" role="group" aria-label="Период готовности">
              <button type="button" className={mode === "today" ? "active" : ""} aria-pressed={mode === "today"} onClick={() => setMode("today")}>
                Сегодня
              </button>
              <button type="button" className={mode === "week" ? "active" : ""} aria-pressed={mode === "week"} onClick={() => showWeek(picked ?? undefined)}>
                7 дней
              </button>
            </div>
          </div>

          {mode === "week" && week.length > 0 && <DayStrip days={week} selected={shown.date} onSelect={setPicked} today={t.date} />}

          {mode === "today" && r.index == null && lastWithData && (
            <div className="banner small">
              За сегодня данных ещё нет: сон, HRV и пульс покоя Garmin отдаёт после пробуждения.{" "}
              <button type="button" className="link-btn" onClick={() => showWeek(lastWithData.date)}>
                Показать {dayShort(lastWithData.date)}
              </button>
            </div>
          )}

          <div className="today-grid">
            <section className="card hero">
              <div className="eyebrow">{shown.date === t.date ? "Готовность сегодня" : `Готовность · ${dayShort(shown.date)}`}</div>
              <Gauge value={shown.index} />
              <div className="hero-level">{shown.level ?? "недостаточно данных"}</div>
              <p className="hero-advice">{shown.advice}</p>
              {shown.garmin?.score != null && (
                <div className="muted small">
                  Garmin Training Readiness: <strong>{shown.garmin.score}</strong>
                  {shown.garmin.recovery_time_h ? ` · восстановление ${shown.garmin.recovery_time_h} ч` : ""}
                </div>
              )}
            </section>

            <section className="card">
              <h2 className="card-title">Из чего складывается</h2>
              {shown.components.map((c) => (
                <ComponentRow key={c.key} c={c} />
              ))}
            </section>
          </div>

          <section>
            <h2>Флаги</h2>
            <div className="flags">
              {shown.flags.map((f) => (
                <div key={f.key} className={`flag ${f.active ? "on" : ""}`}>
                  <span className="flag-icon" aria-hidden>
                    {f.active ? "!" : "✓"}
                  </span>
                  <span>
                    {f.label}
                    <span className="muted small"> · {f.detail}</span>
                  </span>
                  <span className="sr-only">{f.active ? "активен" : "нет"}</span>
                </div>
              ))}
            </div>
          </section>

          {t.load && (
            <section>
              <h2>Нагрузка на утро</h2>
              <div className="stats">
                {[
                  ["CTL (форма, 42 дня)", t.load.ctl.toFixed(0)],
                  ["ATL (усталость, 7 дней)", t.load.atl.toFixed(0)],
                  ["TSB (свежесть)", `${t.load.tsb > 0 ? "+" : ""}${t.load.tsb.toFixed(0)}`],
                  ["ACWR", t.load.acwr?.toFixed(2) ?? "—"],
                  ["Бег за 7 дней", `${t.load.run_km_7d.toFixed(1)} км`],
                ].map(([label, value]) => (
                  <div key={label} className="card stat">
                    <div className="stat-value">{value}</div>
                    <div className="stat-label">{label}</div>
                  </div>
                ))}
              </div>
              <p className="muted small">
                Подробнее — на странице <Link href="/form">«Форма»</Link>.
              </p>
            </section>
          )}

          <section>
            <h2>Тренировка на сегодня</h2>
            {t.garmin_workouts.map((w) => (
              <GarminWorkoutCard key={w.id} w={w} />
            ))}
            {t.planned_workouts.length === 0 && t.garmin_workouts.length === 0 ? (
              <div className="card muted">
                Сегодня отдых: ни в нашем плане, ни в календаре Garmin тренировок нет — <Link href="/plan">план</Link>.
              </div>
            ) : (
              t.planned_workouts.map((w) => (
                <div key={w.id} className={`card planned ${w.hard ? "hard" : ""}`}>
                  <div className="row space">
                    <strong>{w.title}</strong>
                    <span className="muted small">{STATUS_LABELS[w.status] ?? w.status}</span>
                  </div>
                  {w.description && <p className="small">{w.description}</p>}
                  {w.hard && r.index != null && (r.index < (t.coach?.readiness_floor ?? 30) || r.red_flags >= 2) && t.proposals.length === 0 && (
                    <div className="banner warn small">Готовность низкая — интенсивную сегодня лучше заменить лёгким бегом. Нажмите «Проверить сейчас» ниже.</div>
                  )}
                </div>
              ))
            )}
            {t.activities_today.length > 0 && (
              <ul>
                {t.activities_today.map((a) => (
                  <li key={a.id}>
                    <Link href={`/activities/view?id=${a.id}`}>
                      {a.start_local} {sportLabel(a.sport)}
                    </Link>{" "}
                    {a.km ? `${a.km} км` : ""} {a.pace_per_km ? `· ${a.pace_per_km}/км` : ""} {a.avg_hr ? `· пульс ${a.avg_hr}` : ""}
                  </li>
                ))}
              </ul>
            )}
          </section>

          {t.week && <WeekCard w={t.week} />}

          <ProposalsSection t={t} />
        </>
      )}
    </>
  );
}
