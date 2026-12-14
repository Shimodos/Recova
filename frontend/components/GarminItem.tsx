import Link from "next/link";
import type { GarminItem, GarminStep } from "@/lib/api";

export function GarminSteps({ steps }: { steps: GarminStep[] }) {
  return (
    <ol className="steps">
      {steps.map((s, i) => (
        <li key={i}>
          <strong>{s.label}</strong>
          {s.end ? ` ${s.end}` : ""}
          {s.target ? ` — ${s.target}` : ""}
          {s.note && <span className="muted"> · {s.note}</span>}
          {s.steps && <GarminSteps steps={s.steps} />}
        </li>
      ))}
    </ol>
  );
}

const minutes = (s: number) => `${Math.round(s / 60)} мин`;

/** Тренировка из календаря Garmin (план Garmin Coach или поставленная руками): только просмотр. */
export function GarminWorkoutCard({ w }: { w: GarminItem }) {
  const d = w.details;
  return (
    <div className="card planned garmin">
      <div className="row space">
        <div>
          <div className="eyebrow">{w.from_plan ? "План Garmin Coach" : "Календарь Garmin"}</div>
          <strong>{w.title}</strong>
        </div>
        <span className={`small ${w.done ? "st-ok" : "muted"}`}>
          {w.done ? (
            <Link href={`/activities/view?id=${w.done.id}`}>выполнена{w.done.km ? ` · ${w.done.km} км` : ""}</Link>
          ) : d?.estimated_duration_s ? (
            `≈ ${minutes(d.estimated_duration_s)}`
          ) : null}
        </span>
      </div>
      {d?.description && <p className="small">{d.description}</p>}
      {d?.steps && d.steps.length > 0 && <GarminSteps steps={d.steps} />}
      <p className="muted small">Тренировка уже в календаре Garmin и на часах — отправлять её не нужно.</p>
    </div>
  );
}
