"use client";

import "leaflet/dist/leaflet.css";

import { Circle, CircleMarker, MapContainer, Polyline, Popup, TileLayer, Tooltip, useMapEvents } from "react-leaflet";

export interface Facility {
  id: string; name: string; kind: string; lat: number; lon: number; synthetic: boolean;
  beds_total: number; beds_free: number; icu_total: number; icu_free: number; ed_waiting: number; ed_capacity: number;
  ed_load: "low" | "medium" | "high" | "unknown"; disease_today: Record<string, number>; disease_7d: Record<string, number>;
  surge: { disease: string; today: number; baseline: number }[];
}

const ED_COLOR = { low: "#16a34a", medium: "#f59e0b", high: "#dc2626", unknown: "#64748b" };

function ClickToPick({ onPick }: { onPick: (lat: number, lon: number) => void }) {
  useMapEvents({ click: (e) => onPick(e.latlng.lat, e.latlng.lng) });
  return null;
}

export default function DistrictMap({ facilities, layer, pickup, route, onPick }: {
  facilities: Facility[]; layer: "capacity" | "disease"; pickup: [number, number] | null;
  route: [number, number][] | null; onPick: (lat: number, lon: number) => void;
}) {
  return (
    <MapContainer center={[22.76, 75.78]} zoom={10} scrollWheelZoom className="h-full w-full rounded-2xl" aria-label="Map of Indore district">
      <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
      <ClickToPick onPick={onPick} />
      {layer === "disease" && facilities.map((f) => {
        const cases = f.disease_today.fever ?? 0;
        return (
          <Circle key={`heat-${f.id}`} center={[f.lat, f.lon]} radius={600 + cases * 250}
            pathOptions={{ color: f.surge.length ? "#dc2626" : "#f97316", fillColor: f.surge.length ? "#dc2626" : "#fb923c",
              fillOpacity: Math.min(0.55, 0.12 + cases / 60), weight: f.surge.length ? 2 : 0 }}>
            <Tooltip>{f.name}: fever {cases} · dengue {f.disease_today.dengue ?? 0} today</Tooltip>
          </Circle>
        );
      })}
      {facilities.map((f) => (
        <CircleMarker key={f.id} center={[f.lat, f.lon]} radius={f.synthetic ? 9 : 13}
          pathOptions={{ color: "#0f172a", weight: f.synthetic ? 1 : 3, fillColor: f.icu_free > 0 ? "#087e79" : f.icu_total ? "#dc2626" : "#94a3b8", fillOpacity: 0.9 }}>
          <Popup>
            <b>{f.name}</b><br />{f.kind}<br />
            Beds free {f.beds_free}/{f.beds_total} · ICU free {f.icu_free}/{f.icu_total}<br />
            ED load: <span style={{ color: ED_COLOR[f.ed_load] }}>{f.ed_load}</span> ({f.ed_waiting} waiting)<br />
            Today: fever {f.disease_today.fever}, dengue {f.disease_today.dengue}, diarrhoea {f.disease_today.diarrhoea}
            {f.surge.length > 0 && <><br /><b style={{ color: "#dc2626" }}>Surge: {f.surge.map((s) => s.disease).join(", ")}</b></>}
          </Popup>
          <Tooltip direction="top" offset={[0, -8]}>{f.name.replace(" (synthetic)", "")}: ICU {f.icu_free}/{f.icu_total}</Tooltip>
        </CircleMarker>
      ))}
      {pickup && <CircleMarker center={pickup} radius={7} pathOptions={{ color: "#7c3aed", fillColor: "#a78bfa", fillOpacity: 1 }}><Tooltip permanent>Pickup</Tooltip></CircleMarker>}
      {route && <Polyline positions={route} pathOptions={{ color: "#7c3aed", weight: 4, dashArray: "8 6" }} />}
    </MapContainer>
  );
}
