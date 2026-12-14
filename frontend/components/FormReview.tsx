"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { api, type FormFinding } from "@/lib/api";

const SECTION: Record<string, string> = {
  base: "Аэробная база",
  load: "Нагрузка",
  recovery: "Восстановление",
  marathon: "Готовность к марафону",
};
const CONFIDENCE: Record<FormFinding["confidence"], string> = {
  high: "уверенность высокая",
  medium: "уверенность средняя",
  low: "уверенность низкая",
};

function day(iso: string): string {
  const [y, m, d] = iso.slice(0, 10).split("-");
  return `${d}.${m}.${y}`;
}

/** Разбор формы моделью ИИ. Числа под выводами — из сводки сервера (facts), а не из текста модели. */
export function FormReviewCard() {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["form-review"],
    queryFn: api.formReview,
    refetchInterval: (query) => (query.state.data?.running ? 3000 : false),
  });
  const start = useMutation({
    mutationFn: (force: boolean) => api.startFormReview(force),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["form-review"] }),
  });
  const v = q.data;

  // Данные изменились (или разбора ещё нет) — пересчитать один раз за открытие страницы.
  const asked = useRef(false);
  const auto = !!v && v.enabled && v.stale && !v.running && !v.error;
  useEffect(() => {
    if (auto && !asked.current) {
      asked.current = true;
      start.mutate(false);
    }
  }, [auto, start]);

  if (!v || (!v.enabled && !v.review)) return null;
  const busy = v.running || start.isPending;
  const r = v.review;

  return (
    <section className="card form-review" aria-busy={busy}>
      <div className="form-review-head">
        <div>
          <div className="eyebrow">Разбор формы · ИИ</div>
          {v.as_of && (
            <div className="muted small">
              по данным на {day(v.as_of)}
              {v.stale && !busy ? " · данные с тех пор изменились" : ""}
            </div>
          )}
        </div>
        {v.enabled && (
          <button className="btn ghost" disabled={busy} onClick={() => start.mutate(true)}>
            {busy ? "Модель пишет разбор…" : "Обновить"}
          </button>
        )}
      </div>
      {(v.error || start.isError) && <div className="banner error">{v.error ?? (start.error as Error).message}</div>}
      {!r ? (
        <p className="muted">{busy ? "Первый разбор занимает до минуты." : "Разбора пока нет."}</p>
      ) : (
        <>
          <p className="form-review-summary">{r.summary}</p>
          <div className="form-review-sections">
            {r.sections.map((s) => (
              <div key={s.key}>
                <h3>{SECTION[s.key] ?? s.key}</h3>
                {s.findings.map((f, i) => (
                  <div key={i} className="form-finding">
                    <p>{f.text}</p>
                    <details>
                      <summary>
                        <span className={`conf conf-${f.confidence}`}>{CONFIDENCE[f.confidence]}</span> · на чём основано
                      </summary>
                      <ul>
                        {f.facts.map((id) => (
                          <li key={id}>{v.facts?.[id] ?? id}</li>
                        ))}
                      </ul>
                    </details>
                  </div>
                ))}
              </div>
            ))}
          </div>
          {r.watch.length > 0 && (
            <div className="form-review-watch">
              <h3>На что смотреть дальше</h3>
              <ul>
                {r.watch.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            </div>
          )}
          {!!v.missing?.length && <p className="muted small">Не хватило данных: {v.missing.join("; ")}.</p>}
          <p className="muted small">
            Текст написала модель ИИ по цифрам приложения. Это описание тренированности, а не медицинское заключение.
          </p>
        </>
      )}
    </section>
  );
}
