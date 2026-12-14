"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ReferenceArea, type MouseHandlerDataParam } from "recharts";

// Палитра под мягкую светлую тему (поверхность #ececee). Проверена validate_palette.js из справочника dataviz:
// все проверки пройдены; бирюзовый ниже 3:1 к фону (2,84) — поэтому у графиков всегда легенда и подсказка.
// Для одной серии — чёрный «чернильный» цвет, как прогресс-бар в макете.
const LIGHT = {
  s1: "#2f6fd0",
  s2: "#e5482f",
  s3: "#0f9d8a",
  ink: "#1d1d1f",
  grid: "#dcdce0",
  axis: "#c5c5cb",
  ink2: "#7d7d84",
  band: "#dfe3ea",
  surface: "#f4f4f6",
  critical: "#e5482f",
};

export type Palette = typeof LIGHT;

export function usePalette(): Palette {
  return LIGHT;
}

/** Плавная линия для плотных дневных рядов: B-сплайн (basis) сглаживает дневную «пилу», не проходя через каждую точку;
 *  точное значение дня — в подсказке, детали — при приближении. */
export const smooth = { type: "basis", strokeLinecap: "round", strokeLinejoin: "round", dot: false, isAnimationActive: false } as const;
/** Для редких рядов с точками (по неделям): monotone — плавно, но через каждую точку и без выдуманных пиков. */
export const smoothExact = { ...smooth, type: "monotone" } as const;

const monthFmt = new Intl.DateTimeFormat("ru-RU", { month: "short", year: "2-digit" });
const dayFmt = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short" });

export const tickMonth = (iso: string) => monthFmt.format(new Date(`${iso}T12:00:00`));
export const tickDay = (iso: string) => dayFmt.format(new Date(`${iso}T12:00:00`));

export function mmss(sec: number | null | undefined): string {
  if (sec == null) return "—";
  const s = Math.round(sec);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export function hms(sec: number | null | undefined): string {
  if (sec == null) return "—";
  const s = Math.round(sec);
  return `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

export function ChartCard({ title, note, children, empty, controls }: { title: string; note?: ReactNode; children: ReactNode; empty?: boolean; controls?: ReactNode }) {
  return (
    <figure className="card chart-card">
      <figcaption>
        <div className="chart-head">
          <div className="chart-title">{title}</div>
          {note && <div className="muted small">{note}</div>}
        </div>
        {controls}
      </figcaption>
      {empty ? <p className="muted small">Нет данных за выбранный период.</p> : children}
    </figure>
  );
}

// ---------------------------------------------------------------- приближение

const MIN_POINTS = 4;

/** Видимое окно [a, b] (индексы включительно) над рядом из len точек. */
function useWindow(len: number) {
  const [win, setWin] = useState<[number, number] | null>(null);
  useEffect(() => setWin(null), [len]); // новый период — снова весь ряд
  const full: [number, number] = [0, Math.max(0, len - 1)];
  const [a, b] = win ?? full;
  const set = useCallback(
    (x: number, y: number) => {
      const span = Math.max(MIN_POINTS - 1, Math.round(y - x));
      if (span >= len - 1) return setWin(null);
      const start = Math.max(0, Math.min(len - 1 - span, Math.round(x)));
      setWin([start, start + span]);
    },
    [len],
  );
  /** factor < 1 — приблизить, > 1 — отдалить; center — доля ширины (0..1), вокруг которой. */
  const zoom = useCallback(
    (factor: number, center = 0.5) => {
      const span = b - a;
      const next = Math.max(MIN_POINTS - 1, Math.round(span * factor));
      const pivot = a + span * center;
      set(pivot - next * center, pivot - next * center + next);
    },
    [a, b, set],
  );
  return { a, b, zoomed: win !== null, set, zoom, reset: () => setWin(null), canZoomIn: b - a > MIN_POINTS - 1 };
}

export type ZoomHandlers = {
  onMouseDown: (s: MouseHandlerDataParam) => void;
  onMouseMove: (s: MouseHandlerDataParam) => void;
  onMouseUp: () => void;
  onMouseLeave: () => void;
};

/**
 * Карточка графика с приближением: протянуть мышью по графику — приблизить выделенный участок;
 * кнопки «+» / «−» — приблизить или отдалить вокруг середины, Ctrl + колесо (или щипок на тачпаде) — вокруг курсора;
 * бегунок под графиком сдвигает видимый участок; «⟲» — весь период.
 * children получают видимые строки, обработчики мыши для графика и область выделения (вставить внутрь графика).
 */
export function ZoomCard<T extends Record<string, unknown>>({
  title,
  note,
  data,
  xKey,
  empty,
  children,
}: {
  title: string;
  note?: ReactNode;
  data: T[];
  xKey: keyof T & string;
  empty?: boolean;
  children: (rows: T[], handlers: ZoomHandlers, selection: ReactNode) => ReactNode;
}) {
  const w = useWindow(data.length);
  const rows = useMemo(() => data.slice(w.a, w.b + 1), [data, w.a, w.b]);
  const [drag, setDrag] = useState<{ from: number; to: number } | null>(null);
  const box = useRef<HTMLDivElement>(null);

  const idx = (s: MouseHandlerDataParam) => {
    const i = Number(s.activeTooltipIndex);
    return Number.isFinite(i) ? i : null;
  };
  const handlers: ZoomHandlers = {
    onMouseDown: (s) => {
      const i = idx(s);
      if (i != null) setDrag({ from: i, to: i });
    },
    onMouseMove: (s) => {
      const i = idx(s);
      if (drag && i != null) setDrag({ ...drag, to: i });
    },
    onMouseUp: () => {
      if (drag && Math.abs(drag.to - drag.from) >= MIN_POINTS - 1) {
        const [x, y] = [Math.min(drag.from, drag.to), Math.max(drag.from, drag.to)];
        w.set(w.a + x, w.a + y);
      }
      setDrag(null);
    },
    onMouseLeave: () => setDrag(null),
  };

  // Ctrl + колесо / щипок: обработчик не пассивный, иначе браузер приблизит всю страницу
  const zoomRef = useRef(w.zoom);
  zoomRef.current = w.zoom;
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const center = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
      zoomRef.current(e.deltaY < 0 ? 0.8 : 1.25, center);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [empty]);

  const selection =
    drag && drag.from !== drag.to && rows[drag.from] && rows[drag.to] ? (
      <ReferenceArea
        x1={rows[Math.min(drag.from, drag.to)][xKey] as string}
        x2={rows[Math.max(drag.from, drag.to)][xKey] as string}
        fill="#1d1d1f"
        fillOpacity={0.08}
        stroke="#1d1d1f"
        strokeOpacity={0.25}
        ifOverflow="extendDomain"
      />
    ) : null;

  const controls =
    !empty && data.length > MIN_POINTS ? (
      <div className="zoom-ctl" role="group" aria-label="Масштаб">
        <button type="button" className="icon-btn sm" onClick={() => w.zoom(0.5)} disabled={!w.canZoomIn} title="Приблизить" aria-label="Приблизить">
          +
        </button>
        <button type="button" className="icon-btn sm" onClick={() => w.zoom(2)} disabled={!w.zoomed} title="Отдалить" aria-label="Отдалить">
          −
        </button>
        <button type="button" className="icon-btn sm" onClick={w.reset} disabled={!w.zoomed} title="Весь период" aria-label="Весь период">
          ⟲
        </button>
      </div>
    ) : null;

  return (
    <ChartCard title={title} note={note} empty={empty} controls={controls}>
      <div ref={box} className={`chart-box ${drag ? "zooming" : ""}`}>
        {children(rows, handlers, selection)}
      </div>
      {w.zoomed && <PanBar len={data.length} a={w.a} b={w.b} onMove={(start) => w.set(start, start + (w.b - w.a))} />}
      {!w.zoomed && data.length > MIN_POINTS * 3 && <div className="muted small zoom-hint">Протяните по графику, чтобы приблизить участок.</div>}
    </ChartCard>
  );
}

/** Дорожка под увеличенным графиком: бегунок — видимый участок; тянуть бегунок или щёлкнуть по дорожке. */
function PanBar({ len, a, b, onMove }: { len: number; a: number; b: number; onMove: (start: number) => void }) {
  const track = useRef<HTMLDivElement>(null);
  const span = b - a;
  const left = (a / Math.max(1, len - 1)) * 100;
  const width = Math.max(2, (span / Math.max(1, len - 1)) * 100);
  const startAt = (clientX: number, grab: number) => {
    const r = track.current!.getBoundingClientRect();
    const frac = (clientX - r.left) / r.width;
    onMove(frac * (len - 1) - grab);
  };
  const onThumbDown = (e: React.PointerEvent) => {
    e.stopPropagation();
    const r = track.current!.getBoundingClientRect();
    const grab = ((e.clientX - r.left) / r.width) * (len - 1) - a; // где взялись за бегунок
    const move = (ev: PointerEvent) => startAt(ev.clientX, grab);
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };
  return (
    <div ref={track} className="pan" onPointerDown={(e) => startAt(e.clientX, span / 2)} role="scrollbar" aria-orientation="horizontal" aria-valuemin={0} aria-valuemax={len - 1} aria-valuenow={a} aria-label="Сдвиг участка">
      <div className="pan-thumb" style={{ left: `${left}%`, width: `${width}%` }} onPointerDown={onThumbDown} />
    </div>
  );
}

/** Подписи оси X по длине видимого участка: дни — до ~13 месяцев, дальше месяцы. */
export function tickFor<T extends Record<string, unknown>>(rows: T[], key: keyof T & string): (iso: string) => string {
  if (rows.length < 2) return tickDay;
  const first = new Date(`${String(rows[0][key])}T12:00:00`).getTime();
  const last = new Date(`${String(rows[rows.length - 1][key])}T12:00:00`).getTime();
  return (last - first) / 86_400_000 > 400 ? tickMonth : tickDay;
}

export function axisProps(p: Palette) {
  return {
    stroke: p.axis,
    tick: { fill: p.ink2, fontSize: 12 },
    tickLine: false,
    axisLine: false,
  } as const;
}

export function tooltipProps(p: Palette) {
  return {
    contentStyle: {
      background: p.surface,
      border: "none",
      borderRadius: 14,
      fontSize: 13,
      boxShadow: "-4px -4px 10px rgba(255,255,255,0.9), 6px 8px 18px rgba(150,156,168,0.45)",
    },
    labelStyle: { color: p.ink2 },
    cursor: { stroke: p.axis, strokeWidth: 1 },
  } as const;
}
