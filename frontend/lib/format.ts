export const SPORT_LABELS: Record<string, string> = {
  running: "Бег",
  trail_running: "Трейл",
  treadmill_running: "Дорожка",
  track_running: "Стадион",
  strength_training: "Силовая",
  indoor_cardio: "Кардио",
  cycling: "Велосипед",
  walking: "Ходьба",
  hiking: "Поход",
  lap_swimming: "Бассейн",
  open_water_swimming: "Открытая вода",
  stand_up_paddleboarding_v2: "SUP",
  yoga: "Йога",
  rowing_v2: "Гребля",
  breathwork: "Дыхание",
};

export const WORKOUT_LABELS: Record<string, string> = {
  easy: "Лёгкий",
  long: "Длинная",
  tempo: "Темп",
  intervals: "Интервалы",
  marathon_pace: "Темп забега",
  recovery: "Восстановительный",
  race: "Забег",
  rest: "Отдых",
  cross: "Велосипед",
  strength: "Силовая",
};

export const PHASE_LABELS: Record<string, string> = { base: "База", build: "Развитие", specific: "Спецподготовка", taper: "Подводка" };

export const STATUS_LABELS: Record<string, string> = {
  planned: "в плане",
  modified: "изменена", // перенос или корректировка (M6)
  pushed: "на часах",
  done: "выполнена",
  changed: "сделано иначе",
  skipped: "пропущена",
};

export const DAYS_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];

export function hmsFromSec(s: number | null | undefined): string {
  if (!s) return "—";
  return `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

export function parseHms(text: string): number | null {
  const parts = text.trim().split(":").map(Number);
  if (!text.trim() || parts.some((p) => Number.isNaN(p))) return null;
  const [h, m = 0, s = 0] = parts;
  return h * 3600 + m * 60 + s;
}

export const RUN_SPORTS =["running", "trail_running", "treadmill_running", "track_running"];

export const sportLabel = (s: string) => SPORT_LABELS[s] ?? s;

export function duration(sec: number | null | undefined): string {
  if (sec == null) return "—";
  const s = Math.round(sec);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

export function pace(secPerKm: number | null | undefined): string {
  if (!secPerKm) return "—";
  const s = Math.round(secPerKm);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}/км`;
}

export function km(meters: number | null | undefined, digits = 2): string {
  if (!meters) return "—";
  return `${(meters / 1000).toFixed(digits)} км`;
}

export function num(v: number | null | undefined, digits = 0, unit = ""): string {
  if (v == null) return "—";
  return `${v.toFixed(digits)}${unit}`;
}

const dateFmt = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", year: "numeric" });
const timeFmt = new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" });

export function date(isoDate: string): string {
  return dateFmt.format(new Date(`${isoDate}T12:00:00`));
}

/** start_time_local — «настенное» время без пояса, показываем как есть */
export function localTime(naive: string | null): string {
  if (!naive) return "";
  return timeFmt.format(new Date(`${naive.slice(0, 19)}Z`));
}

const dtFmt = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

export function dateTime(iso: string | null): string {
  return iso ? dtFmt.format(new Date(iso)) : "—";
}
