"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, type Settings } from "@/lib/api";
import { DAYS_SHORT, hmsFromSec, pace } from "@/lib/format";

function DayPicker({ value, onChange, label }: { value: number[]; onChange: (v: number[]) => void; label: string }) {
  return (
    <div className="days" role="group" aria-label={label}>
      {DAYS_SHORT.map((d, i) => {
        const on = value.includes(i);
        return (
          <button key={d} type="button" className={on ? "active" : ""} aria-pressed={on} onClick={() => onChange(on ? value.filter((x) => x !== i) : [...value, i].sort())}>
            {d}
          </button>
        );
      })}
    </div>
  );
}

/** Тренер в Telegram: привязка чата одноразовым кодом, проверка, отключение. */
function TelegramCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["telegram"], queryFn: api.telegram, refetchInterval: (query) => (query.state.data?.pair_code ? 3000 : false) });
  const done = () => qc.invalidateQueries({ queryKey: ["telegram"] });
  const pair = useMutation({ mutationFn: api.telegramPair, onSuccess: done });
  const unlink = useMutation({ mutationFn: api.telegramUnlink, onSuccess: done });
  const test = useMutation({ mutationFn: api.telegramTest });
  const t = q.data;
  const err = (pair.error ?? unlink.error ?? test.error) as Error | null;
  return (
    <section className="card">
      <h2 className="card-title">Тренер в Telegram</h2>
      {!t ? (
        <p className="muted small">Загрузка…</p>
      ) : !t.enabled ? (
        <p className="small">
          Тренер может сам писать в Telegram: утром — готовность, тренировка и вопрос о боли, днём — предложения изменить план с кнопками «Принять» и «Отклонить».
          Создайте бота у <strong>@BotFather</strong> (команда /newbot), впишите токен в <code>.env</code> как <code>GC_TELEGRAM_BOT_TOKEN=…</code> и перезапустите API.
        </p>
      ) : t.linked ? (
        <>
          <p className="small">
            Подключено{t.chat_name ? `: ${t.chat_name}` : ""}{t.bot_username ? ` · бот @${t.bot_username}` : ""}. Сводка приходит утром после синка, предложения — сразу.
          </p>
          <div className="row">
            <button type="button" className="btn ghost" disabled={test.isPending} onClick={() => test.mutate()}>
              {test.isPending ? "Отправляю…" : "Прислать сводку сейчас"}
            </button>
            <button type="button" className="btn ghost" disabled={unlink.isPending} onClick={() => unlink.mutate()}>
              Отключить
            </button>
            {test.isSuccess && <span className="ok-text small">Отправлено — проверьте Telegram.</span>}
          </div>
        </>
      ) : t.pair_code ? (
        <p className="small">
          Откройте бота{t.bot_username ? (
            <>
              {" "}
              <a href={`https://t.me/${t.bot_username}`} target="_blank" rel="noreferrer">
                @{t.bot_username}
              </a>
            </>
          ) : null}{" "}
          и отправьте ему: <code className="pair-code">/start {t.pair_code}</code>
          <br />
          <span className="muted">Код действует 15 минут. Страница обновится сама, когда бот подтвердит.</span>
        </p>
      ) : (
        <div className="row">
          <button type="button" className="btn" disabled={pair.isPending} onClick={() => pair.mutate()}>
            {pair.isPending ? "Проверяю токен…" : "Подключить Telegram"}
          </button>
        </div>
      )}
      {t?.enabled && !t.running && <p className="small warn-text">Бот не запущен: перезапустите API.</p>}
      {t?.last_error && <p className="small warn-text">Последняя ошибка: {t.last_error}</p>}
      {err && <div className="banner error small">{err.message}</div>}
    </section>
  );
}

export default function SettingsPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const [s, setS] = useState<Settings | null>(null);
  const [daysTouched, setDaysTouched] = useState(false);
  useEffect(() => {
    if (q.data) {
      setS(q.data.settings);
      setDaysTouched(false);
    }
  }, [q.data]);
  const save = useMutation({
    mutationFn: (body: Partial<Settings>) => api.saveSettings(body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["settings"] });
      qc.invalidateQueries({ queryKey: ["plan"] });
    },
  });

  if (q.isError) return <div className="banner error">{(q.error as Error).message}</div>;
  if (!s || !q.data) return <p className="muted">Загрузка…</p>;
  const f = q.data.form;
  const set = <K extends keyof Settings>(k: K, v: Settings[K]) => setS({ ...s, [k]: v });
  const runZones = s.hr_zones?.RUNNING?.floors;

  return (
    <>
      <h1>Настройки</h1>
      <form
        className="settings"
        onSubmit={(e) => {
          e.preventDefault();
          // дни по истории не сохраняем, пока их не меняли: иначе они «замёрзнут» и перестанут следовать за тренировками
          const { run_days, long_run_day, run_days_auto, ...rest } = s;
          save.mutate(run_days_auto && !daysTouched ? rest : { ...rest, run_days, long_run_day });
        }}
      >
        <section className="card">
          <h2 className="card-title">План</h2>
          <p className="small">
            Дистанцию, дату и цель вы выбираете в мастере на странице <Link href="/plan">«План»</Link> — тренер покажет прогноз по данным часов и варианты времени.
          </p>
          <label>
            Начать план не раньше
            <input type="date" value={s.plan_start} onChange={(e) => set("plan_start", e.target.value)} />
            <span className="muted small">Например, после текущего плана или забега в Garmin. Пусто — с ближайшего понедельника. В мастере можно указать другую дату.</span>
          </label>
        </section>

        <section className="card">
          <h2 className="card-title">Неделя</h2>
          <div className="field">
            <span>Дни бега</span>
            <DayPicker
              label="Дни бега"
              value={s.run_days}
              onChange={(v) => {
                setDaysTouched(true);
                set("run_days", v);
              }}
            />
            {s.run_days_auto && !daysTouched && (
              <span className="muted small">Сейчас — по вашей истории тренировок за 8 недель (для марафона тренер добавит 4-й день). Измените, чтобы задать свои.</span>
            )}
          </div>
          <label>
            День длинной пробежки
            <select
              value={s.long_run_day}
              onChange={(e) => {
                setDaysTouched(true);
                set("long_run_day", Number(e.target.value));
              }}
            >
              {DAYS_SHORT.map((d, i) => (
                <option key={d} value={i}>
                  {d}
                </option>
              ))}
            </select>
          </label>
          <div className="field">
            <span>Турник / силовая</span>
            <DayPicker label="Дни силовой" value={s.strength_days} onChange={(v) => set("strength_days", v)} />
          </div>
          <div className="field">
            <span>Велосипед</span>
            <DayPicker label="Дни велосипеда" value={s.cross_days} onChange={(v) => set("cross_days", v)} />
          </div>
          <label>
            Длинная — не больше {Math.round(s.long_run_max_share * 100)}% недельного объёма
            <input type="range" min={0.2} max={0.6} step={0.05} value={s.long_run_max_share} onChange={(e) => set("long_run_max_share", Number(e.target.value))} />
            <span className="muted small">
              В спеке — 30%. При 40–60 км в неделю это ограничивает длинную 12–18 км; для марафона обычно нужно 28–32 км в пике.
            </span>
          </label>
        </section>

        <section className="card">
          <h2 className="card-title">Корректировки и расчёты</h2>
          <label>
            Режим корректировок (этап M6)
            <select value={s.adjust_mode} onChange={(e) => set("adjust_mode", e.target.value as Settings["adjust_mode"])}>
              <option value="suggest">Только предлагать</option>
              <option value="auto">Применять автоматически</option>
            </select>
          </label>
          <label>
            Отправка тренировок на часы
            <select value={s.watch_push} onChange={(e) => set("watch_push", e.target.value as Settings["watch_push"])}>
              <option value="manual">По кнопке на странице «План»</option>
              <option value="auto">Автоматически после каждого синка</option>
            </select>
          </label>
          <label>
            Коэффициенты TRIMP
            <select value={s.trimp_sex} onChange={(e) => set("trimp_sex", e.target.value as Settings["trimp_sex"])}>
              <option value="male">мужские (0,64 / 1,92)</option>
              <option value="female">женские (0,86 / 1,67)</option>
            </select>
          </label>
        </section>

        <section className="card">
          <h2 className="card-title">Пульс и форма по данным</h2>
          <dl className="kv">
            <dt>Макс. / покоя / ПАНО</dt>
            <dd>
              {s.max_hr ?? "—"} / {s.rest_hr ?? "—"} / {s.lthr ?? "—"}
            </dd>
            <dt>Зоны бега (нижние границы Z1–Z5)</dt>
            <dd>{runZones ? runZones.join(" · ") : "—"}</dd>
            <dt>Лёгкий бег</dt>
            <dd>
              пульс {f.easy_hr[0]}–{f.easy_hr[1]}, темп ≈ {pace(f.easy_pace_s)}
            </dd>
            <dt>Объём (4 / 8 недель)</dt>
            <dd>
              {f.weekly_km_4w} / {f.weekly_km_8w} км в неделю
            </dd>
            <dt>Самая длинная за 8 недель</dt>
            <dd>{f.longest_run_km_8w} км</dd>
            <dt>Прогноз Garmin 5К / полумарафон / марафон</dt>
            <dd>
              {hmsFromSec(f.pred_5k_s)} / {hmsFromSec(f.pred_hm_s)} / {hmsFromSec(f.pred_m_s)}
            </dd>
          </dl>
          <p className="muted small">Зоны берутся из Garmin при импорте архива. Garmin: {q.data.garmin_logged_in ? "вход выполнен" : "нужен вход"} · <Link href="/import">импорт архива</Link></p>
        </section>

        <div className="row sticky-actions">
          <button className="btn" type="submit" disabled={save.isPending}>
            {save.isPending ? "Сохранение…" : "Сохранить"}
          </button>
          {save.isSuccess && (
            <span className="ok-text">
              Сохранено. <Link href="/plan">Перейти к плану →</Link>
            </span>
          )}
          {save.isError && <span className="field-error">{(save.error as Error).message}</span>}
        </div>
      </form>
      <div className="settings">
        <TelegramCard />
      </div>
    </>
  );
}
