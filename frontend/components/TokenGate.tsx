"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { API_BASE, NEEDS_TOKEN, UNAUTHORIZED_EVENT, api, clearToken, getToken } from "@/lib/api";

/** Облачная версия (сайт на GitHub Pages): без токена доступа к API показываем форму входа.
 *  Токен хранится только в этом браузере (localStorage). Локальная версия проходит насквозь. */
export function TokenGate({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  // null — ещё не знаем (до монтирования localStorage недоступен, а статический HTML один для всех)
  const [authed, setAuthed] = useState<boolean | null>(NEEDS_TOKEN ? null : true);

  useEffect(() => {
    if (!NEEDS_TOKEN) return;
    setAuthed(!!getToken());
    const onUnauthorized = () => {
      clearToken();
      qc.clear();
      setAuthed(false);
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [qc]);

  if (authed === null) return <p className="muted">Загрузка…</p>;
  if (!authed) return <TokenForm onDone={() => setAuthed(true)} />;
  return <>{children}</>;
}

function TokenForm({ onDone }: { onDone: () => void }) {
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    const value = token.trim();
    if (!value) return;
    setBusy(true);
    setError(null);
    try {
      // проверяем токен до сохранения, чтобы не пускать с опечаткой
      const res = await fetch(`${API_BASE}/api/status`, { headers: { Authorization: `Bearer ${value}` } });
      if (res.status === 401) throw new Error("Токен не подошёл.");
      if (!res.ok) throw new Error(`API ответил ${res.status}.`);
      api.setToken(value);
      onDone();
    } catch (e) {
      setError(e instanceof TypeError ? "API недоступен. Проверьте связь и попробуйте ещё раз." : (e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h1>Вход</h1>
      <p className="small muted">
        Токен доступа выдаёт скрипт <code>deploy/fly-secrets.ps1</code>. Он сохранится только в этом браузере.
      </p>
      <form
        className="settings"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <label>
          Токен доступа
          <input type="password" autoComplete="current-password" value={token} onChange={(e) => setToken(e.target.value)} autoFocus />
        </label>
        <div className="row">
          <button type="submit" className="btn" disabled={busy || !token.trim()}>
            {busy ? "Проверяю…" : "Войти"}
          </button>
        </div>
        {error && <div className="banner error small">{error}</div>}
      </form>
    </section>
  );
}
