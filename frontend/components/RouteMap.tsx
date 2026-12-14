"use client";

import "leaflet/dist/leaflet.css";
import type { Map as LeafletMap } from "leaflet";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Track, TrackPoint } from "@/lib/api";
import { pace } from "@/lib/format";

/** Подложка — тайлы OpenStreetMap: только этот адрес по HTTPS и видимая подпись (правила тайлов OSM). */
const OSM_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const OSM_ATTR = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';

// пять ступеней — цвета пульсовых зон приложения (--z1…--z5): от спокойного к быстрому/высокому
const STEPS = ["#8fb8de", "#4f9a5b", "#e0b13a", "#e07b39", "#c0392b"];

type Mode = "pace" | "hr";

/** Границы ступеней по квантилям этой пробежки: цвет показывает, где было быстрее или тяжелее, чем обычно в ней же. */
function bins(values: number[]): number[] {
  const v = [...values].sort((a, b) => a - b);
  return [0.2, 0.4, 0.6, 0.8].map((q) => v[Math.floor(q * (v.length - 1))]);
}

function stepOf(x: number, edges: number[]): number {
  let i = 0;
  while (i < edges.length && x > edges[i]) i++;
  return i;
}

export function RouteMap({ track }: { track: Track }) {
  const box = useRef<HTMLDivElement>(null);
  const mapRef = useRef<LeafletMap | null>(null);
  const [mode, setMode] = useState<Mode>("pace");
  const [hover, setHover] = useState<TrackPoint | null>(null);
  const pts = track.points;

  // для темпа «быстрее» = меньше секунд на км, поэтому шкалу берём по скорости (−темп)
  const scale = useMemo(() => {
    const vals = pts.map((p) => (mode === "pace" ? (p[3] ? -p[3] : null) : p[4])).filter((x): x is number => x != null);
    return vals.length ? bins(vals) : null;
  }, [pts, mode]);

  useEffect(() => {
    let cancelled = false;
    const el = box.current;
    if (!el || pts.length < 2) return;
    // Leaflet обращается к window при импорте — грузим только в браузере
    import("leaflet").then((L) => {
      if (cancelled || !box.current) return;
      const map = L.map(el, { scrollWheelZoom: false });
      mapRef.current = map;
      L.tileLayer(OSM_URL, { maxZoom: 19, attribution: OSM_ATTR }).addTo(map);
      const line = pts.map((p) => [p[0], p[1]] as [number, number]);
      map.fitBounds(L.latLngBounds(line), { padding: [24, 24] });

      // отрезки между соседними точками — цвет по ступени темпа или пульса
      for (let i = 1; i < pts.length; i++) {
        const p = pts[i];
        const v = mode === "pace" ? (p[3] ? -p[3] : null) : p[4];
        const color = v != null && scale ? STEPS[stepOf(v, scale)] : "#9a9aa0";
        L.polyline([line[i - 1], line[i]], { color, weight: 5, opacity: 0.9, lineCap: "round" }).addTo(map);
      }
      track.laps.forEach((ll, i) =>
        L.circleMarker(ll, { radius: 5, color: "#111113", weight: 2, fillColor: "#fff", fillOpacity: 1 })
          .bindTooltip(`Круг ${i + 1}`)
          .addTo(map),
      );
      L.circleMarker(line[0], { radius: 7, color: "#fff", weight: 2, fillColor: "#1f8a4c", fillOpacity: 1 }).bindTooltip("Старт").addTo(map);
      L.circleMarker(line[line.length - 1], { radius: 7, color: "#fff", weight: 2, fillColor: "#111113", fillOpacity: 1 })
        .bindTooltip("Финиш")
        .addTo(map);

      // ближайшая к курсору точка трека (в пикселях) — км, темп, пульс под картой
      const cursor = L.circleMarker(line[0], { radius: 6, color: "#111113", weight: 2, fillColor: "#fff", fillOpacity: 1, interactive: false });
      map.on("mousemove", (e) => {
        const at = map.latLngToContainerPoint(e.latlng);
        let best = -1;
        let bestD = 30 * 30;
        line.forEach((ll, i) => {
          const q = map.latLngToContainerPoint(ll);
          const d = (q.x - at.x) ** 2 + (q.y - at.y) ** 2;
          if (d < bestD) {
            bestD = d;
            best = i;
          }
        });
        if (best >= 0) {
          cursor.setLatLng(line[best]).addTo(map);
          setHover(pts[best]);
        } else {
          cursor.remove();
          setHover(null);
        }
      });
      map.on("mouseout", () => {
        cursor.remove();
        setHover(null);
      });
    });
    return () => {
      cancelled = true;
      mapRef.current?.remove();
      mapRef.current = null;
    };
  }, [pts, track.laps, mode, scale]);

  const legend =
    scale &&
    (mode === "pace"
      ? [
          "медленнее " + pace(-scale[0]),
          `${pace(-scale[0])}–${pace(-scale[1])}`,
          `${pace(-scale[1])}–${pace(-scale[2])}`,
          `${pace(-scale[2])}–${pace(-scale[3])}`,
          "быстрее " + pace(-scale[3]),
        ]
      : ["ниже " + scale[0], `${scale[0]}–${scale[1]}`, `${scale[1]}–${scale[2]}`, `${scale[2]}–${scale[3]}`, "выше " + scale[3]]);

  return (
    <div className="route">
      <div className="route-head">
        <div className="seg" role="group" aria-label="Цвет маршрута">
          <button type="button" className={mode === "pace" ? "active" : ""} aria-pressed={mode === "pace"} onClick={() => setMode("pace")}>
            Темп
          </button>
          <button type="button" className={mode === "hr" ? "active" : ""} aria-pressed={mode === "hr"} onClick={() => setMode("hr")}>
            Пульс
          </button>
        </div>
        <span className="small muted route-hover" aria-live="polite">
          {hover
            ? `${hover[2] != null ? hover[2].toFixed(2) + " км" : ""} · ${hover[3] ? pace(hover[3]) : "—"} · ${hover[4] ? `пульс ${hover[4]}` : "пульс —"}`
            : "Наведите на маршрут"}
        </span>
      </div>
      <div ref={box} className="route-map" role="img" aria-label="Карта маршрута" />
      {legend && (
        <div className="route-legend small">
          {legend.map((label, i) => (
            <span key={i}>
              <i style={{ background: STEPS[i] }} aria-hidden />
              {label}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
