"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { api, type SyncRun } from "@/lib/api";
import { dateTime } from "@/lib/format";

const STATUS_TEXT: Record<SyncRun["status"], string> = {
  running: "идёт",
  ok: "успешно",
  partial: "с ошибками",
  error: "ошибка",
  auth_required: "нужен вход",
};

export function SyncPanel() {
  const qc = useQueryClient();
  const status = useQuery({
    queryKey: ["status"],
    queryFn: api.status,
    refetchInterval: (q) => (q.state.data?.sync_running ? 3000 : 60_000),
  });
  const sync = useMutation({
    mutationFn: api.sync,
    onSuccess: () => {
      // поток синка уже запущен — показать это сразу, не дожидаясь следующего опроса
      qc.setQueryData(["status"], (old: typeof status.data) => (old ? { ...old, sync_running: true } : old));
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["status"] });
    },
  });

  const s = status.data;
  const last = s?.last_sync;
  const running = s?.sync_running || sync.isPending;
  const liveRun = running && last?.status === "running" ? last : null; // запись идущего синка

  // когда синк закончился (running: true → false) — перечитать всё: «Сегодня», форму, план, алкоголь, тренировки.
  // Раньше обновлялся только список тренировок, и «Сегодня» до 5 минут показывало данные до синка.
  // Признак — сменилось время окончания последнего синка: так ловится и синк по расписанию, который мог
  // пройти между опросами статуса (в покое — раз в минуту).
  const prevFinished = useRef<string | null | undefined>(undefined);
  useEffect(() => {
    const now = s?.last_sync?.finished_at ?? null;
    if (s && prevFinished.current !== undefined && now && now !== prevFinished.current) {
      qc.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "status" });
    }
    if (s) prevFinished.current = now;
  }, [s, s?.last_sync?.finished_at, qc]);

  if (status.isError) return <div className="banner error">API недоступно: запустите бэкенд (см. README).</div>;
  if (!s) return null;

  return (
    <>
      {(!s.garmin_logged_in || last?.status === "auth_required") && (
        <div className="banner warn">
          <strong>Нужно войти в Garmin.</strong> В папке <code>backend</code> выполните{" "}
          <code>uv run python -m app.garmin.login</code> и введите email, пароль и код MFA. Пароль не сохраняется.
        </div>
      )}
      <div className="sync-panel card">
        <div>
          <div className="eyebrow">{running ? "Синхронизация" : "Последняя синхронизация"}</div>
          {running ? (
            <div className="sync-live" role="status">
              <span className="spinner" aria-hidden />
              {s.sync_waiting
                ? "ждёт: идёт загрузка истории ночей, синк начнётся после её текущей порции (до минуты)"
                : liveRun
                  ? `идёт с ${dateTime(liveRun.started_at)} — обычно около минуты`
                  : "запускается…"}
            </div>
          ) : last ? (
            <div>
              {dateTime(last.finished_at ?? last.started_at)} · <span className={`st st-${last.status}`}>{STATUS_TEXT[last.status]}</span>
              {last.message && <span className="muted"> · {last.message}</span>}
            </div>
          ) : (
            <div>ещё не было</div>
          )}
          <div className="muted small">
            Автоматически: {s.sync_times}
            {s.nights_loading && " · в фоне загружается история ночей"}
          </div>
          <div className="muted small">
            База: {s.database === "postgresql" ? "облако (Postgres)" : "на этом компьютере (SQLite)"} ·{" "}
            {s.backup.enabled
              ? s.backup.running
                ? "снимается копия…"
                : s.backup.last
                  ? `копия ${dateTime(s.backup.last)}, всего ${s.backup.count}, раз в ${s.backup.every_days} дн.`
                  : "копий ещё нет — первая после синка"
              : "копии выключены (GC_BACKUP_DIR в .env)"}
          </div>
        </div>
        <button className="btn" disabled={!s.garmin_logged_in || running} aria-busy={running} onClick={() => sync.mutate()}>
          {running && <span className="spinner light" aria-hidden />}
          {running ? "Синхронизация…" : "Синхронизировать"}
        </button>
      </div>
      {sync.isError && <div className="banner error">{(sync.error as Error).message}</div>}
    </>
  );
}
