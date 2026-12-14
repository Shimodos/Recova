"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { api, type CoachKey, type PlanPreview, type PlanSpec, type PlanView, type PlanWeek, type PlanWorkout } from "@/lib/api";
import { DAYS_SHORT, PHASE_LABELS, STATUS_LABELS, WORKOUT_LABELS, date as fmtDate, hmsFromSec, pace } from "@/lib/format";
import { PlanWizard } from "./PlanWizard";

const isoAdd = (iso: string, days: number) => {
  const d = new Date(`${iso}T12:00:00`);
  d.setDate(d.getDate() + days);
  return d.toISOString().slice(0, 10);
};

const todayIso = () => new Date().toLocaleDateString("sv-SE");

function Warnings({ items }: { items: string[] }) {
  if (!items.length) return null;
  return (
    <div className="banner warn">
      <strong>Предупреждения генератора</strong>
      <ul>
        {items.map((w) => (
          <li key={w}>{w}</li>
        ))}
      </ul>
      <Link href="/settings">Изменить настройки</Link>
    </div>
  );
}

function WorkoutChip({ w, onOpen, draggable }: { w: PlanWorkout; onOpen: () => void; draggable: boolean }) {
  const kind = w.type in WORKOUT_LABELS ? w.type : "easy";
  return (
    <button
      type="button"
      className={`wchip t-${kind} ${w.hard ? "hard" : ""} st-${w.status ?? "planned"}`}
      draggable={draggable}
      onDragStart={(e) => {
        e.dataTransfer.setData("text/plain", String(w.id));
        e.dataTransfer.effectAllowed = "move";
      }}
      onClick={onOpen}
      title={w.title}
    >
      <span className="wchip-type">{WORKOUT_LABELS[w.type] ?? w.type}</span>
      {w.km ? <span className="wchip-km">{w.km} км</span> : null}
      {w.status && w.status !== "planned" && <span className="wchip-status">{STATUS_LABELS[w.status] ?? w.status}</span>}
      {w.actual && <span className="wchip-actual">факт {w.actual.km} км</span>}
    </button>
  );
}

function WeekRow({ week, onOpen, onDrop, editable }: { week: PlanWeek; onOpen: (w: PlanWorkout) => void; onDrop: (id: number, date: string) => void; editable: boolean }) {
  const today = todayIso();
  const [over, setOver] = useState<string | null>(null);
  const pct = week.planned_km ? Math.min(100, ((week.actual_km ?? 0) / week.planned_km) * 100) : 0;
  return (
    <tr className={week.current ? "current-week" : undefined} id={week.current ? "current-week" : undefined}>
      <th scope="row" className="week-head">
        <div>
          Неделя {week.n} <span className="muted small">{fmtDate(week.start).replace(/ г\.$/, "")}</span>
        </div>
        <div className={`phase p-${week.phase}`}>
          {PHASE_LABELS[week.phase]}
          {week.deload ? " · разгрузка" : ""}
        </div>
        <div className="small">
          {week.actual_km != null ? `${week.actual_km} / ` : ""}
          {week.planned_km} км
        </div>
        {week.actual_km != null && (
          <div className="meter thin" aria-label="Выполнено от плана">
            <div className="meter-fill s-good" style={{ width: `${pct}%` }} />
          </div>
        )}
      </th>
      {DAYS_SHORT.map((_, i) => {
        const day = isoAdd(week.start, i);
        const items = week.workouts.filter((w) => w.date === day);
        const droppable = editable && day >= today;
        return (
          <td
            key={day}
            className={`day ${day === today ? "today" : ""} ${over === day ? "drop-over" : ""} ${day < today ? "past" : ""}`}
            onDragOver={(e) => {
              if (!droppable) return;
              e.preventDefault();
              setOver(day);
            }}
            onDragLeave={() => setOver(null)}
            onDrop={(e) => {
              e.preventDefault();
              setOver(null);
              const id = Number(e.dataTransfer.getData("text/plain"));
              if (id && droppable) onDrop(id, day);
            }}
          >
            <div className="day-num">{new Date(`${day}T12:00:00`).getDate()}</div>
            {(week.garmin ?? [])
              .filter((g) => g.date === day)
              .map((g) => (
                <div key={g.id} className="wchip t-garmin" title={`В календаре Garmin: ${g.title}`}>
                  <span className="wchip-type">{g.is_race ? "Забег Garmin" : "Garmin"}</span>
                  <span className="wchip-km">{g.title}</span>
                </div>
              ))}
            {items.map((w, k) => (
              <WorkoutChip key={w.id ?? k} w={w} onOpen={() => onOpen(w)} draggable={editable && !!w.id && w.date >= today && w.type !== "race"} />
            ))}
          </td>
        );
      })}
    </tr>
  );
}

function Calendar({ weeks, editable, onOpen, onDrop }: { weeks: PlanWeek[]; editable: boolean; onOpen: (w: PlanWorkout) => void; onDrop: (id: number, date: string) => void }) {
  return (
    <div className="table-wrap">
      <table className="calendar">
        <thead>
          <tr>
            <th />
            {DAYS_SHORT.map((d) => (
              <th key={d}>{d}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {weeks.map((w) => (
            <WeekRow key={w.n} week={w} onOpen={onOpen} onDrop={onDrop} editable={editable} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function StepList({ steps }: { steps: Record<string, unknown>[] }) {
  const target = (t: Record<string, number | string>) =>
    t?.type === "pace" ? `${pace(t.from_s_per_km as number)} – ${pace(t.to_s_per_km as number)}` : t?.type === "hr" ? `пульс ${t.low}–${t.high}` : "";
  const names: Record<string, string> = { warmup: "Разминка", cooldown: "Заминка", run: "Бег", interval: "Отрезок", recovery: "Отдых трусцой", walk: "Ходьба" };
  // шаг по времени (бег/ходьба) или по дистанции; у ходьбы цели нет
  const amount = (s: Record<string, unknown>) =>
    s.duration_s != null ? `${Math.round((s.duration_s as number) / 6) / 10} мин` : `${((s.distance_m as number) / 1000).toFixed(1)} км`;
  return (
    <ol className="steps">
      {steps.map((s, i) =>
        s.kind === "repeat" ? (
          <li key={i}>
            Повторить {String(s.count)} раз{[2, 3, 4].includes(Number(s.count) % 10) && ![12, 13, 14].includes(Number(s.count) % 100) ? "а" : ""}:
            <StepList steps={s.steps as Record<string, unknown>[]} />
          </li>
        ) : (
          <li key={i}>
            {names[s.kind as string] ?? String(s.kind)} {amount(s)}
            {s.target ? ` — ${target(s.target as Record<string, number | string>)}` : ""}
          </li>
        ),
      )}
    </ol>
  );
}

// те же типы, что backend/app/watch/workout_json.py: PUSH_TYPES
const WATCH_TYPES = new Set(["easy", "long", "tempo", "intervals", "marathon_pace", "recovery", "race"]);
const FINAL = new Set(["done", "changed", "skipped"]);

function Details({ w, onClose }: { w: PlanWorkout & { structure?: Record<string, unknown>[] | null }; onClose: () => void }) {
  return (
    <div className="card details" role="dialog" aria-label={w.title}>
      <div className="row space">
        <strong>{w.title}</strong>
        <button className="btn ghost" onClick={onClose} aria-label="Закрыть">
          ×
        </button>
      </div>
      <div className="muted small">
        {fmtDate(w.date)} · {STATUS_LABELS[w.status ?? "planned"] ?? w.status}
        {w.hard ? " · интенсивная" : ""}
      </div>
      {w.description && <p>{w.description}</p>}
      {w.structure && <StepList steps={w.structure} />}
      {w.id && WATCH_TYPES.has(w.type) && !FINAL.has(w.status ?? "") && (
        <p className="small">
          {w.on_watch ? "В календаре Garmin, появится на часах после синхронизации. " : "На часах ещё нет. "}
          <a
            href="#"
            onClick={(e) => {
              e.preventDefault();
              api.downloadWorkoutFit(w.id!).catch((err: Error) => alert(err.message));
            }}
          >
            Скачать .fit
          </a>{" "}
          <span className="muted">— если календарь Garmin не сработал: скопировать по USB в папку GARMIN/NewFiles.</span>
        </p>
      )}
      {w.actual && (
        <p className="small">
          Факт: <Link href={`/activities/view?id=${w.actual.id}`}>{w.actual.km} км</Link>
          {w.actual.pace_s_per_km ? `, ${pace(w.actual.pace_s_per_km)}` : ""}
          {w.actual.avg_hr ? `, пульс ${Math.round(w.actual.avg_hr)}` : ""}
        </p>
      )}
    </div>
  );
}

/** Смена тренера посреди плана: прошлое не трогаем, будущее с сегодняшнего дня пересобирается. */
function CoachSwitch({ current, onDone }: { current: CoachKey; onDone: () => void }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["coaches"], queryFn: api.coaches, staleTime: Infinity });
  const [pick, setPick] = useState<CoachKey | null>(null);
  const change = useMutation({
    mutationFn: (c: CoachKey) => api.changeCoach(c),
    onSuccess: () => {
      qc.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "status" });
      onDone();
    },
  });
  return (
    <section className="card coach-switch">
      <h2 className="card-title">Сменить тренера</h2>
      <p className="small muted">
        Выполненные и прошедшие тренировки останутся как есть. С сегодняшней невыполненной тренировки новый тренер пересоберёт план до забега от вашей текущей формы;
        тренировки на часах на ближайшие 7 дней будут заменены.
      </p>
      <div className="choices">
        {(list.data ?? [])
          .filter((c) => c.key !== current)
          .map((c) => (
            <button key={c.key} type="button" className={`choice ${pick === c.key ? "selected" : ""}`} aria-pressed={pick === c.key} onClick={() => setPick(c.key)}>
              <span className="choice-main">{c.name}</span>
              <span className="small">{c.tagline}</span>
            </button>
          ))}
      </div>
      {change.isError && <div className="banner error">{(change.error as Error).message}</div>}
      <div className="row">
        <button type="button" className="btn" disabled={!pick || change.isPending} onClick={() => pick && change.mutate(pick)}>
          {change.isPending ? "Пересобираю план…" : "Сменить с сегодняшнего дня"}
        </button>
        <button type="button" className="btn ghost" onClick={onDone}>
          Отмена
        </button>
      </div>
    </section>
  );
}

export default function PlanPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  const [preview, setPreview] = useState<PlanPreview | null>(null);
  const [spec, setSpec] = useState<PlanSpec | null>(null);
  const [wizard, setWizard] = useState(false);
  const [open, setOpen] = useState<PlanWorkout | null>(null);
  const [moveError, setMoveError] = useState<string | null>(null);
  const [switching, setSwitching] = useState(false);
  const scrolled = useRef(false);

  const create = useMutation({
    mutationFn: (s: PlanSpec | null) => api.planCreate(s ?? undefined),
    onSuccess: () => {
      setPreview(null);
      setSpec(null);
      setWizard(false);
      qc.invalidateQueries({ queryKey: ["plan"] });
      qc.invalidateQueries({ queryKey: ["today"] });
    },
  });
  const move = useMutation({
    mutationFn: ({ id, date }: { id: number; date: string }) => api.moveWorkout(id, date),
    onSuccess: () => {
      setMoveError(null);
      qc.invalidateQueries({ queryKey: ["plan"] });
    },
    onError: (e) => setMoveError((e as Error).message),
  });

  // Отправка на часы идёт в фоне; ждём запись kind=watch новее той, что была до нажатия.
  const [pushFrom, setPushFrom] = useState<number | null>(null);
  const watchRuns = useQuery({
    queryKey: ["watch-runs"],
    queryFn: () => api.syncRuns("watch", 1),
    refetchInterval: (query) => {
      if (pushFrom === null) return false;
      const last = query.state.data?.[0];
      return !last || last.id <= pushFrom || last.status === "running" ? 2000 : false;
    },
  });
  const lastPush = watchRuns.data?.[0];
  const pushing = pushFrom !== null && (!lastPush || lastPush.id <= pushFrom || lastPush.status === "running");
  const [shownRun, setShownRun] = useState<number | null>(null);
  useEffect(() => {
    if (pushFrom !== null && !pushing) {
      setPushFrom(null);
      setShownRun(lastPush?.id ?? null);
      qc.invalidateQueries({ queryKey: ["plan"] });
    }
  }, [pushFrom, pushing, lastPush, qc]);
  const push = useMutation({
    mutationFn: api.pushPlan,
    onMutate: () => setPushFrom(watchRuns.data?.[0]?.id ?? 0),
    onError: () => setPushFrom(null),
  });

  const plan: PlanView | null | undefined = q.data?.plan;
  useEffect(() => {
    if (plan && !scrolled.current) {
      document.getElementById("current-week")?.scrollIntoView({ block: "center" });
      scrolled.current = true;
    }
  }, [plan]);

  if (q.isError) return <div className="banner error">{(q.error as Error).message}</div>;
  if (q.isLoading) return <p className="muted">Загрузка…</p>;

  return (
    <>
      <div className="toolbar">
        <h1>{plan ? plan.name : "План"}</h1>
        {plan && (
          <span className="muted">
            {fmtDate(plan.race_date)} · {plan.goal_time_s ? `цель ${hmsFromSec(plan.goal_time_s)}` : "цель — добежать"} · до старта {plan.weeks_to_race} нед.
            {plan.coach ? ` · тренер ${plan.coach.name}` : ""}
          </span>
        )}
        {plan?.coach && !wizard && !preview && (
          <button type="button" className="btn ghost" onClick={() => setSwitching((v) => !v)} aria-expanded={switching}>
            Сменить тренера
          </button>
        )}
        <button
          className="btn ghost"
          onClick={() => {
            setPreview(null);
            setWizard(true);
          }}
          disabled={wizard && !preview}
        >
          {plan ? "Новый план…" : "Составить план"}
        </button>
        {plan && (
          <button className="btn" onClick={() => push.mutate()} disabled={pushing || push.isPending} title="Тренировки ближайших 7 дней — в календарь Garmin Connect">
            {pushing ? "Отправляю…" : "Отправить на часы"}
          </button>
        )}
      </div>
      {push.isError && <div className="banner error">{(push.error as Error).message}</div>}
      {lastPush && lastPush.id === shownRun && lastPush.message && (
        <div className={`banner ${lastPush.status === "ok" ? "ok" : "error"}`}>
          {lastPush.message}
          {Array.isArray(lastPush.stats?.errors) && (lastPush.stats.errors as string[]).length > 0 && (
            <ul className="small">
              {(lastPush.stats.errors as string[]).map((e) => (
                <li key={e}>{e}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {switching && plan?.coach && !wizard && !preview && <CoachSwitch current={plan.coach.key} onDone={() => setSwitching(false)} />}
      {wizard && !preview && (
        <PlanWizard
          onPreview={(s, p) => {
            setSpec(s);
            setPreview(p);
          }}
          onCancel={() => setWizard(false)}
        />
      )}

      {preview && (
        <section className="card preview">
          <div className="row space">
            <strong>
              Предпросмотр: {preview.weeks.length} нед. с {fmtDate(preview.start)}, пик {preview.reached_km} из {preview.peak_km} км/нед
            </strong>
            <div className="row">
              <button className="btn" onClick={() => create.mutate(spec)} disabled={create.isPending}>
                {plan ? "Заменить текущий план" : "Сохранить план"}
              </button>
              <button className="btn ghost" onClick={() => setPreview(null)} title="Вернуться к выбору цели">
                Назад
              </button>
            </div>
          </div>
          {create.isError && <div className="banner error">{(create.error as Error).message}</div>}
          <p className="small">
            Старт {fmtDate(preview.race_date)}, {preview.goal_time_s ? `цель ${hmsFromSec(preview.goal_time_s)}` : "цель — добежать"}. Дни бега:{" "}
            {preview.run_days.map((d) => DAYS_SHORT[d]).join(", ")}, длинная — {DAYS_SHORT[preview.long_run_day]}.
            {preview.auto_target ? ` Дату выбрал тренер: ${preview.auto_target}` : ""}
          </p>
          {preview.start_note && <p className="muted small">Календарь Garmin: {preview.start_note}</p>}
          <p className="muted small">
            Темпы: забега {pace(preview.paces.race as number)}, пороговый {pace(preview.paces.threshold as number)}, интервалы {pace(preview.paces.interval as number)}; лёгкий — по пульсу{" "}
            {(preview.paces.easy_hr as number[]).join("–")}.
          </p>
          <Warnings items={preview.warnings} />
          <Calendar weeks={preview.weeks} editable={false} onOpen={setOpen} onDrop={() => {}} />
        </section>
      )}

      {!plan && !preview && !wizard && (
        <div className="card">
          <p>Плана ещё нет. Нажмите «Составить план»: выберите дистанцию, тренер покажет прогноз по данным часов, варианты времени и распишет подготовку.</p>
        </div>
      )}

      {plan && !preview && !wizard && (
        <>
          {plan.inputs?.auto_target && <p className="muted small">Дату и цель выбрал тренер. {plan.inputs.auto_target}</p>}
          {plan.garmin_note && <p className="muted small">Календарь Garmin: {plan.garmin_note}</p>}
          {plan.weeks.some((w) => (w.garmin ?? []).some((g) => w.workouts.some((x) => x.date === g.date && x.type !== "strength" && x.type !== "cross"))) && (
            <div className="banner warn">
              <strong>Наложение с календарём Garmin.</strong> В некоторые дни плана в Garmin уже стоят свои тренировки — наши на эти дни на часы не уйдут.
              Пересоздайте план («Новый план…»), чтобы он начался после плана Garmin.
            </div>
          )}
          <Warnings items={plan.warnings} />
          {moveError && <div className="banner error">{moveError}</div>}
          <p className="muted small">Перетащите тренировку на другой день — перенос проверяется правилами безопасности. Нажмите на тренировку, чтобы увидеть шаги.</p>
          <Calendar weeks={plan.weeks} editable onOpen={setOpen} onDrop={(id, date) => move.mutate({ id, date })} />
        </>
      )}

      {open && <Details w={open as PlanWorkout & { structure?: Record<string, unknown>[] | null }} onClose={() => setOpen(null)} />}
    </>
  );
}
