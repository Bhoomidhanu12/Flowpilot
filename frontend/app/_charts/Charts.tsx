"use client";

/** Minimal dependency-free SVG charts (accessible: each has a title and a data table fallback). */

export function BarChart({ title, data, max, unit = "", threshold, color = "#087e79" }: {
  title: string; data: { label: string; value: number; secondary?: number }[]; max?: number; unit?: string;
  threshold?: number; color?: string;
}) {
  const top = Math.max(max ?? 0, ...data.map((d) => d.value + (d.secondary ?? 0)), threshold ?? 0, 1);
  const rowH = 22;
  return (
    <figure className="w-full">
      <figcaption className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">{title}</figcaption>
      <svg role="img" aria-label={title} viewBox={`0 0 320 ${data.length * rowH + 4}`} className="w-full">
        {data.map((d, i) => {
          const w = (d.value / top) * 190;
          const w2 = ((d.secondary ?? 0) / top) * 190;
          const over = threshold !== undefined && d.value > threshold;
          return (
            <g key={d.label} transform={`translate(0 ${i * rowH})`}>
              <text x="0" y="14" fontSize="10" fill="#475569">{d.label.length > 22 ? d.label.slice(0, 21) + "…" : d.label}</text>
              <rect x="110" y="4" width={Math.max(1, w)} height="13" rx="3" fill={over ? "#dc2626" : color} />
              {w2 > 0 && <rect x={110 + w} y="4" width={w2} height="13" rx="3" fill="#cbd5e1" />}
              <text x={114 + w + w2} y="14" fontSize="10" fill="#0f172a">{d.value}{unit}{d.secondary !== undefined ? ` / ${d.value + d.secondary}` : ""}</text>
            </g>
          );
        })}
        {threshold !== undefined && <line x1={110 + (threshold / top) * 190} x2={110 + (threshold / top) * 190} y1="0" y2={data.length * rowH} stroke="#dc2626" strokeDasharray="3 3" />}
      </svg>
    </figure>
  );
}

export function ColumnChart({ title, data, unit = "" }: { title: string; data: { label: string; value: number }[]; unit?: string }) {
  const top = Math.max(1, ...data.map((d) => d.value));
  const colW = data.length ? 300 / data.length : 300;
  return (
    <figure className="w-full">
      <figcaption className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">{title}</figcaption>
      <svg role="img" aria-label={title} viewBox="0 0 320 120" className="w-full">
        {data.map((d, i) => {
          const h = (d.value / top) * 90;
          return (
            <g key={d.label}>
              <rect x={10 + i * colW + 1} y={100 - h} width={Math.max(2, colW - 3)} height={h} rx="2" fill="#087e79">
                <title>{`${d.label}: ${d.value}${unit}`}</title>
              </rect>
              {(data.length <= 12 || i % 3 === 0) && <text x={10 + i * colW + colW / 2} y="114" fontSize="8" textAnchor="middle" fill="#64748b">{d.label}</text>}
            </g>
          );
        })}
        <text x="10" y="10" fontSize="8" fill="#64748b">max {top}{unit}</text>
      </svg>
    </figure>
  );
}

export function PairedBars({ title, rows, lowerIsBetter = true }: {
  title: string; rows: { label: string; before: number | null; after: number | null; unit: string }[]; lowerIsBetter?: boolean;
}) {
  return (
    <figure>
      <figcaption className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">{title}</figcaption>
      <div className="space-y-3">
        {rows.map((r) => {
          const top = Math.max(r.before ?? 0, r.after ?? 0, 1);
          const better = r.before !== null && r.after !== null && (lowerIsBetter ? r.after < r.before : r.after > r.before);
          return (
            <div key={r.label}>
              <p className="text-sm font-medium">{r.label}</p>
              {(["before", "after"] as const).map((k) => (
                <div key={k} className="mt-1 flex items-center gap-2 text-xs">
                  <span className="w-20 text-slate-500">{k === "before" ? "Baseline" : "FlowPilot"}</span>
                  <span className="h-3 flex-1 overflow-hidden rounded bg-slate-100">
                    <span className={`block h-full rounded ${k === "before" ? "bg-slate-400" : better ? "bg-emerald-600" : "bg-amber-500"}`}
                      style={{ width: `${((r[k] ?? 0) / top) * 100}%` }} />
                  </span>
                  <span className="w-20 text-right tabular-nums">{r[k] ?? "—"} {r.unit}</span>
                </div>
              ))}
            </div>
          );
        })}
      </div>
    </figure>
  );
}
