"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type SyncRun } from "@/lib/api";
import { dateTime } from "@/lib/format";

type ImportStats = {
  activities?: number;
  activity_range?: [string | null, string | null];
  days_health?: number;
  fit_linked?: number;
  laps?: number;
  errors?: string[];
};

export default function ImportPage() {
  const [file, setFile] = useState<File | null>(null);
  const upload = useMutation({ mutationFn: (f: File) => api.importZip(f) });
  const runs = useQuery({
    queryKey: ["sync-runs"],
    queryFn: () => api.syncRuns("export"),
    refetchInterval: (q) => (q.state.data?.some((r) => r.kind === "export" && r.status === "running") || upload.isPending ? 5000 : false),
  });
  const imports = (runs.data ?? []).filter((r: SyncRun) => r.kind === "export");

  return (
    <>
      <h1>Импорт архива Garmin</h1>
      <div className="card prose">
        <p>
          Архив запрашивается на сайте Garmin в разделе управления данными аккаунта (<em>Export Your Data</em>). Через
          некоторое время приходит письмо со ссылкой на zip.
        </p>
        <p>
          Импорт можно повторять: тренировки обновятся по ID, дни — по дате, уже разобранные FIT пропускаются. Первый импорт
          с разбором FIT занимает несколько минут. Быстрее из терминала:
        </p>
        <pre>uv run python -m app.importers.garmin_export путь\к\архиву.zip</pre>
        <form
          className="upload"
          onSubmit={(e) => {
            e.preventDefault();
            if (file) upload.mutate(file, { onSuccess: () => runs.refetch() });
          }}
        >
          <input type="file" accept=".zip" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <button className="btn" type="submit" disabled={!file || upload.isPending}>
            {upload.isPending ? "Загрузка файла…" : "Импортировать"}
          </button>
        </form>
        {upload.isError && <div className="banner error">{(upload.error as Error).message}</div>}
        {upload.isSuccess && <div className="banner ok">Файл загружен, импорт идёт в фоне.</div>}
      </div>

      <h2>Журнал импорта</h2>
      {imports.length === 0 && <p className="muted">Импортов ещё не было.</p>}
      {imports.map((r) => {
        const s = (r.stats ?? {}) as ImportStats;
        return (
          <div key={r.id} className="card run">
            <div>
              <strong>{dateTime(r.started_at)}</strong> · {r.status === "running" ? "идёт…" : r.status === "ok" ? "готово" : "ошибка"} ·{" "}
              <span className="muted">{r.message}</span>
            </div>
            {r.status !== "running" && (
              <div className="muted small">
                Тренировок {s.activities ?? 0} ({s.activity_range?.[0]} → {s.activity_range?.[1]}), дней здоровья {s.days_health ?? 0}, FIT
                привязано {s.fit_linked ?? 0}, кругов {s.laps ?? 0}
                {s.errors?.length ? `, ошибок ${s.errors.length}` : ""}
              </div>
            )}
          </div>
        );
      })}
    </>
  );
}
