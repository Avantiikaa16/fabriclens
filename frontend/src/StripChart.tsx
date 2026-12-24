import { useState } from "react";
import { format, type Run } from "./api";

export type Row = { label: string; runs: Run[]; color: string };

const W = 520, LEFT = 112, RIGHT = 36, ROW = 44, TOP = 8;

function median(values: number[]): number {
  const s = [...values].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m]! : (s[m - 1]! + s[m]!) / 2;
}

/** Axis step of 1, 2 or 5 times a power of ten, giving about four intervals. */
function niceStep(max: number): number {
  const power = 10 ** Math.floor(Math.log10(max / 4));
  return power * ([1, 2, 5].find((m) => max / (power * m) <= 5) ?? 10);
}

/** Every run as a dot, with the median as a bar. Log scale when values span over 8x. */
export function StripChart({ title, metric, unit, rows }: { title: string; metric: string; unit: string; rows: Row[] }) {
  const [tip, setTip] = useState<{ x: number; y: number; text: string } | null>(null);
  const data = rows.map((r) => ({
    ...r,
    points: r.runs.flatMap((run, i) => {
      const value = run.metrics[metric];
      return typeof value === "number" ? [{ value, run: i + 1 }] : [];
    }),
  }));
  const all = data.flatMap((r) => r.points.map((p) => p.value));
  if (!all.length) return null;
  const min = Math.min(...all), max = Math.max(...all);
  const log = min > 0 && max / min > 8;
  const lo = log ? 10 ** Math.floor(Math.log10(min)) : 0;
  const step = niceStep(max || 1);
  const hi = log ? 10 ** Math.ceil(Math.log10(max)) : Math.ceil((max || 1) / step) * step;
  const x = (v: number) => {
    const t = log ? Math.log(v / lo) / Math.log(hi / lo) : (v - lo) / (hi - lo);
    return LEFT + t * (W - LEFT - RIGHT);
  };
  const ticks = log
    ? Array.from({ length: Math.round(Math.log10(hi / lo)) + 1 }, (_, i) => lo * 10 ** i)
    : Array.from({ length: Math.round(hi / step) + 1 }, (_, i) => i * step);
  const bottom = TOP + rows.length * ROW;

  return (
    <figure className="min-w-0">
      <figcaption className="text-sm font-medium">
        {title} <span className="font-normal text-muted">{log ? "(log scale)" : ""}</span>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${bottom + 24}`} className="mt-1 w-full" role="group" aria-label={title}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={x(t)} x2={x(t)} y1={TOP} y2={bottom} stroke="var(--line)" />
            <text x={x(t)} y={bottom + 16} textAnchor="middle" fontSize="11" fill="var(--muted)">{format(t, unit)}</text>
          </g>
        ))}
        {data.map((r, i) => {
          const y = TOP + i * ROW + ROW / 2;
          return (
            <g key={r.label}>
              <text x={LEFT - 12} y={y + 4} textAnchor="end" fontSize="12" fill="var(--ink)">{r.label}</text>
              {r.points.map((p) => {
                const text = `${format(p.value, unit)}, ${r.label.toLowerCase()} run ${p.run}`;
                const show = () => setTip({ x: x(p.value), y, text });
                return (
                  <g key={p.run} tabIndex={0} role="img" aria-label={text} onMouseEnter={show} onFocus={show}
                    onMouseLeave={() => setTip(null)} onBlur={() => setTip(null)}>
                    <circle cx={x(p.value)} cy={y} r="12" fill="transparent" />
                    <circle cx={x(p.value)} cy={y} r="5" fill={r.color} stroke="var(--card)" strokeWidth="2" />
                  </g>
                );
              })}
              {r.points.length > 0 && (
                <line x1={x(median(r.points.map((p) => p.value)))} x2={x(median(r.points.map((p) => p.value)))}
                  y1={y - 14} y2={y + 14} stroke="var(--ink)" strokeWidth="2" pointerEvents="none" />
              )}
            </g>
          );
        })}
        {tip && (
          <g pointerEvents="none" transform={`translate(${Math.min(Math.max(tip.x, 110), W - 110)} ${tip.y < 40 ? tip.y + 34 : tip.y - 22})`}>
            <rect x="-108" y="-14" width="216" height="22" rx="4" fill="var(--ink)" />
            <text textAnchor="middle" y="1" fontSize="11" fill="var(--card)">{tip.text}</text>
          </g>
        )}
      </svg>
    </figure>
  );
}
