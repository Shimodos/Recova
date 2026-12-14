export type Activity = {
  id: number;
  name: string | null;
  sport: string;
  start_time_local: string | null;
  local_date: string;
  duration_s: number | null;
  distance_m: number | null;
  avg_hr: number | null;
  max_hr: number | null;
  avg_pace_s_per_km: number | null;
  avg_speed_mps: number | null;
  elevation_gain_m: number | null;
  avg_cadence_spm: number | null;
  te_aerobic: number | null;
  te_anaerobic: number | null;
  training_load: number | null;
  hr_zones_s: number[] | null;
  has_fit: boolean;
  source: "api" | "export";
};

export type Lap = {
  idx: number;
  duration_s: number | null;
  distance_m: number | null;
  avg_hr: number | null;
  max_hr: number | null;
  avg_pace_s_per_km: number | null;
  avg_cadence_spm: number | null;
  trigger: string | null;
};

export type ActivityDetail = Activity & { laps: Lap[] };

export type SyncRun = {
  id: number;
  kind: "api" | "export" | "watch";
  started_at: string;
  finished_at: string | null;
  status: "running" | "ok" | "partial" | "error" | "auth_required";
  message: string | null;
  stats: Record<string, unknown> | null;
};

export type Status = {
  garmin_logged_in: boolean;
  activities: number;
  last_activity_date: string | null;
  last_sync: SyncRun | null;
  sync_running: boolean;
  sync_waiting: boolean; // нажата кнопка, синк ждёт, пока загрузка истории ночей допишет порцию
  nights_loading: boolean;
  sync_times: string;
  database: "postgresql" | "sqlite";
  backup: { enabled: boolean; dir: string | null; last: string | null; count: number; every_days: number; running: boolean; message: string | null };
};

export type Component = { key: string; label: string; score: number | null; weight: number; value: string; explanation: string };
export type Flag = { key: string; label: string; active: boolean; detail: string };

export type Readiness = {
  date: string;
  index: number | null;
  level: string | null;
  components: Component[];
  flags: Flag[];
  red_flags: number;
  advice: string;
  garmin: { score: number | null; level: string | null; feedback?: string | null; recovery_time_h?: number | null; acwr: number | null } | null;
};

export type BriefActivity = {
  id: number;
  date: string;
  start_local: string | null;
  sport: string;
  name: string | null;
  km: number | null;
  duration_min: number | null;
  pace_per_km: string | null;
  avg_hr: number | null;
};

/** Изменение тренировки в корректировке. У правил (M6) — точное: workout_id, action, from → to; у Claude через MCP — свободное. */
export type ProposalChange = {
  rule?: string;
  action?: "replace" | "move" | string;
  workout_id?: number;
  date?: string;
  to_date?: string;
  from?: string;
  to?: string;
  [k: string]: unknown;
};

export type Proposal = {
  id: number;
  created_at: string;
  date: string | null;
  reason: string;
  changes: ProposalChange[];
  source: string;
  status: string;
  decided_at?: string | null;
  watch?: string | null;
};

/** Маршрут из FIT: точка — [широта, долгота, км от старта, темп с/км, пульс]; laps — концы кругов [широта, долгота]. */
export type TrackPoint = [number, number, number | null, number | null, number | null];
export type Track = { points: TrackPoint[]; laps: [number, number][]; total_points: number; reason: string | null };

/** Отчёт тренера за неделю (backend: app/planner/report.py): общие строки, строки по методу тренера, следующая неделя. */
export type WeekReport = {
  start: string;
  end: string;
  finished: boolean;
  coach: { key: CoachKey; name: string };
  planned_km: number;
  planned_km_to_date: number;
  actual_km: number;
  status: { done: number; changed: number; skipped: number };
  readiness_avg: number | null;
  zones: { easy: number; middle: number; hard: number; minutes: number } | null;
  pain_max: number | null;
  lines: string[];
  coach_lines: string[];
  next: string | null;
};

export type CoachInfo = { key: CoachKey; name: string; tagline: string; tags: string[]; fits: string };

/** Тренер в Telegram: enabled — задан токен бота в .env; linked — чат привязан кодом. */
export type TelegramStatus = {
  enabled: boolean;
  linked: boolean;
  chat_name: string | null;
  bot_username: string | null;
  pair_code: string | null;
  running: boolean;
  last_error: string | null;
};

export type Wellness = { date: string; pain: number; location: string | null; note: string | null };

export type ReviewResult = { proposed: number; applied: number; rules: string[]; on_watch: boolean; errors: string[]; watch?: string | null; llm?: string | null };

export type TodayWorkout = { id: number; type: string; title: string; description: string | null; km: number | null; hard: boolean; status: string };

/** Шаг тренировки Garmin в виде для показа (backend: app/garmin/calendar.py parse_steps). */
export type GarminStep = { kind: string; label: string; end?: string; target?: string; note?: string; steps?: GarminStep[] };

/** Запись календаря Garmin: тренировка (например, план Garmin Coach) или событие (забег). */
export type GarminItem = {
  id: number;
  date: string;
  type: "workout" | "event";
  title: string;
  sport: string | null;
  is_race: boolean;
  from_plan: boolean;
  details: {
    description?: string | null;
    estimated_duration_s?: number | null;
    steps?: GarminStep[];
    distance_km?: number;
    start_time?: string;
  } | null;
  done: BriefActivity | null;
};

export type Today = {
  date: string;
  readiness: Readiness;
  readiness_week: Readiness[]; // 7 дней, от старых к новым, последний — сегодня
  load: { ctl: number; atl: number; tsb: number; acwr: number | null; run_km_7d: number } | null;
  activities_today: BriefActivity[];
  planned_workouts: TodayWorkout[];
  proposals: Proposal[];
  recent_adjustments: Proposal[]; // применённые и откатанные за 3 дня
  wellness: Wellness | null;
  coach: { key: CoachKey; name: string; pain_threshold: number; readiness_floor: number } | null;
  adjust_mode: "suggest" | "auto";
  week: WeekReport | null;
  /** ИИ-разбор (M6): включён ли (есть ключ), идёт ли сейчас, последний вывод без предложения */
  llm: { enabled: boolean; running: boolean; note: { status: "no_change" | "discarded"; reason: string; at: string } | null };
  garmin_workouts: GarminItem[];
  next_race: (GarminItem & { days_left: number }) | null;
};

export type Settings = {
  race_date: string | null;
  race_goal_time_s: number | null;
  race_name: string;
  run_days: number[];
  long_run_day: number;
  strength_days: number[];
  cross_days: number[];
  long_run_max_share: number;
  adjust_mode: "suggest" | "auto";
  trimp_sex: "male" | "female";
  watch_push: "manual" | "auto";
  race_mode: "manual" | "auto";
  plan_start: string;
  coach: CoachKey;
  run_days_auto: boolean;
  max_hr: number | null;
  rest_hr: number | null;
  lthr: number | null;
  hr_zones: Record<string, { method: string; floors: number[]; max_hr: number }> | null;
};

export type CurrentForm = {
  on: string;
  weekly_km_4w: number;
  weekly_km_8w: number;
  longest_run_km_8w: number;
  easy_pace_s: number;
  easy_hr: [number, number];
  threshold_hr: [number, number];
  interval_hr: [number, number];
  pred_5k_s: number | null;
  pred_hm_s: number | null;
  pred_m_s: number | null;
};

export type PlanWorkout = {
  id?: number;
  date: string;
  type: string;
  title: string;
  description?: string | null;
  km: number | null;
  hard: boolean;
  status?: string;
  on_watch?: boolean;
  actual?: { id: number; km: number; pace_s_per_km: number | null; avg_hr: number | null } | null;
};

export type PlanWeek = {
  n: number;
  start: string;
  phase: "base" | "build" | "specific" | "taper";
  deload: boolean;
  target_km: number;
  planned_km: number;
  long_km: number;
  actual_km?: number | null;
  current?: boolean;
  workouts: PlanWorkout[];
  /** чужое в календаре Garmin в дни этой недели (только у сохранённого плана) */
  garmin?: GarminItem[];
};

export type PlanView = {
  id: number;
  name: string;
  race_date: string;
  goal_time_s: number | null;
  distance?: DistanceKey;
  coach?: CoachBrief;
  weeks_to_race: number;
  warnings: string[];
  garmin_note?: string | null;
  inputs: { paces: Record<string, unknown>; peak_km: number; reached_km: number; auto_target?: string | null } | null;
  weeks: PlanWeek[];
};

export type DistanceKey = "5k" | "10k" | "hm" | "m";

/** Выбор в мастере «Новый план». race_date пустая — тренер выбирает самую раннюю безопасную дату. */
export type PlanSpec = { distance: DistanceKey; goal_time_s: number | null; race_date?: string | null; start?: string | null; race_name?: string; coach?: CoachKey };

export type CoachKey = "classic" | "pace" | "polarized" | "gentle" | "runwalk";
export type CoachBrief = { key: CoachKey; name: string; tagline: string };

/** Карточка тренера в мастере: метод и план, который он строит для выбранной цели на данных атлета. */
export type CoachCard = CoachBrief & {
  method: string;
  workouts: string;
  report: string;
  adjust: string;
  fits: string;
  tags: string[];
  ok: boolean;
  warnings: string[];
  plan: {
    start: string;
    race_date: string;
    weeks: number;
    note: string | null;
    peak_km: number;
    reached_km: number;
    long_max_km: number;
    hard_total: number;
    strength_per_week: number;
    cross_per_week: number;
    easy_share: number;
  } | null;
  sample_week: {
    n: number;
    phase: string;
    km: number;
    workouts: { weekday: number; type: string; title: string; km: number | null; hard: boolean; description: string }[];
  } | null;
};

export type CoachOptions = { distance: DistanceKey; goal_time_s: number | null; current: CoachKey; coaches: CoachCard[] };

export type GoalOption = {
  key: "comfort" | "forecast" | "push" | "custom" | "finish";
  label: string;
  goal_time_s: number | null;
  pace_s_per_km: number | null;
  start: string;
  race_date: string;
  weeks: number;
  peak_km: number | null;
  reached_km: number | null;
  warnings: string[];
  ok: boolean;
  note: string | null;
};

export type GoalOptions = {
  distance: DistanceKey;
  distance_name: string;
  distance_km: number;
  prediction_s: number | null;
  prediction_pace_s_per_km: number | null;
  form: CurrentForm & { runs_per_week_4w: number; avg_pace_s: number | null; vo2max: number | null; pred_10k_s: number | null };
  run_days: number[];
  long_run_day: number;
  start: string;
  start_note: string | null;
  options: GoalOption[];
};

export type PlanPreview = { start: string; start_note: string | null; race_date: string; goal_time_s: number | null; auto_target: string | null; distance: DistanceKey; coach?: CoachBrief; run_days: number[]; long_run_day: number; warnings: string[]; paces: Record<string, unknown>; peak_km: number; reached_km: number; weeks: PlanWeek[] };

export type Correlation = { label: string; r: number | null; days: number };

export type FormData = {
  since: string;
  load: { date: string; trimp: number; ctl: number; atl: number; tsb: number; acwr: number | null }[];
  health: { date: string; index: number | null; hrv: number | null; hrv_mean: number | null; hrv_lo: number | null; hrv_hi: number | null; rhr: number | null; rhr_mean: number | null; garmin_score: number | null }[];
  weekly_km: { week: string; km: number }[];
  vo2max_marathon: { week: string; vo2max: number | null; marathon_s: number | null }[];
  aerobic_efficiency: { week: string; pace_s_per_km: number; laps: number }[];
  decoupling: { date: string; activity_id: number; km: number; decoupling_pct: number }[];
  garmin_check: { since: string; atl_vs_garmin_acute: Correlation; acwr_vs_garmin: Correlation; readiness_vs_garmin: Correlation };
};

export type FormFinding = { text: string; facts: string[]; confidence: "high" | "medium" | "low" };

export type FormReview = {
  enabled: boolean; // задан ли ключ ИИ на сервере
  running: boolean;
  error: string | null;
  stale: boolean; // данные с момента разбора изменились
  review: {
    summary: string;
    sections: { key: "base" | "load" | "recovery" | "marathon"; findings: FormFinding[] }[];
    watch: string[];
  } | null;
  created_at?: string;
  as_of?: string;
  facts?: Record<string, string>; // id факта → текст с числом из сводки сервера
  missing?: string[];
};

const TOKEN_KEY = "gc_api_token";

/** Адрес облачного API, вшивается при статической сборке (GitHub Pages).
 *  Пусто — локальный режим: запросы /api/* идут через прокси Next.js. */
export const API_BASE = (process.env.NEXT_PUBLIC_GC_API_URL ?? "").replace(/\/$/, "");
/** Облачному API нужен токен доступа; локальному обычно нет. */
export const NEEDS_TOKEN = API_BASE !== "";

export function getToken(): string | null {
  return typeof window !== "undefined" ? window.localStorage.getItem(TOKEN_KEY) : null;
}

export function clearToken(): void {
  window.localStorage.removeItem(TOKEN_KEY);
}

function headers(): HeadersInit {
  const token = getToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

function directApiOrigin(): string {
  if (API_BASE) return API_BASE;
  const port = process.env.NEXT_PUBLIC_GC_API_PORT ?? "8000";
  return `${window.location.protocol}//${window.location.hostname}:${port}`;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await send(path, init);
  return res.json() as Promise<T>;
}

async function send(path: string, init?: RequestInit): Promise<Response> {
  const url = path.startsWith("/") ? `${API_BASE}${path}` : path;
  const res = await fetch(url, { ...init, headers: { ...headers(), ...init?.headers } });
  if (!res.ok) {
    let detail: string = res.statusText;
    try {
      const d = (await res.json()).detail;
      if (typeof d === "string") detail = d;
      else if (d?.message) detail = d.problems?.length ? `${d.message}: ${d.problems.join("; ")}` : d.message;
    } catch {
      /* тело не JSON */
    }
    // токен не подошёл (сменили на сервере): форма входа покажется снова
    if (res.status === 401 && NEEDS_TOKEN) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    throw new ApiError(res.status, detail);
  }
  return res;
}

export const UNAUTHORIZED_EVENT = "recova:unauthorized";

export type AlcoholPart = { key: string; label: string; value: number; base: number; delta: number; points: number; max: number; unit: string };
export type AlcoholClass = "похоже" | "возможно" | "норма" | "после нагрузки" | "после вечерней тренировки" | "держится" | "мало данных";
export type AlcoholNight = {
  date: string; // утро после ночи
  evening: string; // день недели вечера перед ней
  score: number | null;
  method: "точно" | "грубо" | null; // точно — по первым 3 ч сна (с 01.08.2026), грубо — по итогам ночи
  coarse_score: number | null;
  hrv_night_d?: number;
  resting_hr_d?: number;
  cls: AlcoholClass;
  drinks: number | null;
  note: string | null;
  early_hr_d?: number;
  early_hrv_d?: number;
  bb_change_d?: number;
  sleep_stress_d?: number;
  hrv_night: number | null;
  resting_hr: number | null;
  parts?: AlcoholPart[];
};
export type AlcoholEffect = {
  early_hr_d: number | null;
  early_hrv_d: number | null;
  bb_change_d: number | null;
  sleep_stress_d: number | null;
  hrv_night_d: number | null;
  resting_hr_d: number | null;
  n: number;
};
export type AlcoholPage = {
  nights: AlcoholNight[];
  recent: { date: string; score: number | null; cls: AlcoholClass; drinks: number | null }[];
  monthly: { month: string; count: number; nights: number }[];
  yearly: { year: string; nights: number; precise?: number; coarse?: number; drank?: number; possible?: number; logged?: number }[];
  coarse_check: { n: number; r?: number | null; likely?: number; likely_caught?: number | null; likely_caught_40?: number | null; calm?: number; false_alarm?: number | null };
  weekday: { evening: string; count: number; nights: number }[];
  effect: { drank: AlcoholEffect; normal: AlcoholEffect };
  recovery: { avg_nights: number | null; next_night_ok: number | null; n: number };
  by_dose: (AlcoholEffect & { dose: string; avg_score: number | null })[];
  check: { labeled_yes: number; labeled_no: number; caught: number | null; false_alarm: number | null };
  totals: {
    scored: number;
    precise: number;
    coarse: number;
    drank: number;
    possible: number;
    persistent: number;
    after_load: number;
    after_evening: number;
    logged: number;
    last_90: number;
  };
  thresholds: { likely: number; possible: number };
  coverage: { from: string | null; to: string | null; nights: number; history_start: string | null; missing: number };
  backfill: { running: boolean; done: number; total: number; errors: string[]; started_at: string | null; finished_at: string | null; message: string | null };
};

export const api = {
  status: () => request<Status>("/api/status"),
  activities: (params: { sport?: string; limit: number; offset: number }) => {
    const q = new URLSearchParams({ limit: String(params.limit), offset: String(params.offset) });
    if (params.sport) q.set("sport", params.sport);
    return request<{ total: number; items: Activity[] }>(`/api/activities?${q}`);
  },
  sports: () => request<{ sport: string; count: number }[]>("/api/activities/sports"),
  activity: (id: string) => request<ActivityDetail>(`/api/activities/${id}`),
  activityTrack: (id: string) => request<Track>(`/api/activities/${id}/track`),
  sync: () => request<{ status: string }>("/api/sync", { method: "POST" }),
  syncRuns: (kind?: SyncRun["kind"], limit = 10) =>
    request<SyncRun[]>(`/api/sync/runs?limit=${limit}${kind ? `&kind=${kind}` : ""}`),
  pushPlan: () => request<{ status: string }>("/api/plan/push", { method: "POST" }),
  /** FIT тренировки файлом. Через fetch, а не ссылкой: ссылка не передаёт токен облачному API. */
  downloadWorkoutFit: async (id: number) => {
    const res = await send(`/api/plan/workouts/${id}/fit`);
    const name = /filename="?([^";]+)"?/.exec(res.headers.get("Content-Disposition") ?? "")?.[1] ?? `workout-${id}.fit`;
    const href = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = href;
    a.download = name;
    a.click();
    URL.revokeObjectURL(href);
  },
  today: () => request<Today>("/api/today"),
  form: (days: number) => request<FormData>(`/api/form?days=${days}`),
  formReview: () => request<FormReview>("/api/form/review"),
  startFormReview: (force = false) => request<{ status: string }>(`/api/form/review?force=${force}`, { method: "POST" }),
  settings: () => request<{ settings: Settings; form: CurrentForm; garmin_logged_in: boolean }>("/api/settings"),
  saveSettings: (body: Partial<Settings>) =>
    request<Settings>("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  plan: () => request<{ plan: PlanView | null }>("/api/plan"),
  planOptions: (p: { distance: DistanceKey; race_date?: string | null; start?: string | null; goal_time_s?: number | null }) => {
    const q = new URLSearchParams({ distance: p.distance });
    if (p.race_date) q.set("race_date", p.race_date);
    if (p.start) q.set("start", p.start);
    if (p.goal_time_s) q.set("goal_time_s", String(p.goal_time_s));
    return request<GoalOptions>(`/api/plan/options?${q}`);
  },
  coaches: () => request<CoachInfo[]>("/api/coaches"),
  changeCoach: (coach: CoachKey) =>
    request<{ plan: PlanView; watch: string | null; was_on_watch: number }>("/api/plan/coach", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ coach }),
    }),
  planReport: (start?: string) => request<{ report: WeekReport | null }>(`/api/plan/report${start ? `?start=${start}` : ""}`),
  planCoaches: (spec: PlanSpec) =>
    request<CoachOptions>("/api/plan/coaches", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(spec) }),
  planPreview: (spec?: PlanSpec) =>
    request<PlanPreview>("/api/plan/preview", spec ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(spec) } : { method: "POST" }),
  planCreate: (spec?: PlanSpec) =>
    request<PlanView>("/api/plan", spec ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(spec) } : { method: "POST" }),
  moveWorkout: (id: number, date: string) =>
    request<{ id: number; date: string; status: string }>(`/api/plan/workouts/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ date }),
    }),
  decide: (id: number, decision: "accept" | "reject") =>
    request<Proposal>(`/api/adjustments/${id}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision }),
    }),
  undoAdjustment: (id: number) => request<Proposal>(`/api/adjustments/${id}/undo`, { method: "POST" }),
  saveWellness: (pain: number, location: string | null) =>
    request<{ wellness: Wellness; review: ReviewResult }>("/api/wellness", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pain, location }),
    }),
  reviewNow: () => request<ReviewResult>("/api/review", { method: "POST" }),
  telegram: () => request<TelegramStatus>("/api/telegram"),
  telegramPair: () => request<TelegramStatus>("/api/telegram/pair", { method: "POST" }),
  telegramUnlink: () => request<TelegramStatus>("/api/telegram", { method: "DELETE" }),
  telegramTest: () => request<{ sent: boolean }>("/api/telegram/test", { method: "POST" }),
  alcohol: () => request<AlcoholPage>("/api/alcohol"),
  alcoholMark: (date: string, drinks: number | null, note?: string | null) =>
    request<{ date: string; drinks: number | null }>(`/api/alcohol/log/${date}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ drinks, note: note ?? null }),
    }),
  alcoholBackfill: () => request<{ status: string }>("/api/alcohol/backfill", { method: "POST" }),
  importZip: (file: File) => {
    const body = new FormData();
    body.append("file", file);
    // Напрямую в API (порт 8000), мимо прокси Next.js: он пропускает не больше 10 МБ.
    return request<{ status: string }>(`${directApiOrigin()}/api/import`, { method: "POST", body });
  },
  setToken: (token: string) => window.localStorage.setItem(TOKEN_KEY, token),
};
