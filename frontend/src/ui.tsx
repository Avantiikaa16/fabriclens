import type { ReactNode } from "react";
import { type Comparison, METRIC_NAMES, format } from "./api";

/** The backend names metrics as ['a', 'b']; show their readable names instead. */
export const readable = (text = "") =>
  text.replace(/\[('[^\]]*')\]/g, (_, list: string) =>
    list.split(", ").map((m) => (METRIC_NAMES[m.slice(1, -1)] ?? m).replace(/^[A-Z](?=[a-z])/, (c) => c.toLowerCase())).join(", "));

export const OUTCOMES: Record<string, [string, string]> = {
  confirmed_and_recovered: ["✓", "Confirmed and recovered"],
  not_reproduced: ["–", "Not the cause"],
  partially_reproduced: ["◐", "Partly reproduced"],
  reproduced_but_not_recovered: ["!", "Reproduced, did not recover"],
  inconclusive: ["?", "Inconclusive"],
  regression: ["↓", "Worse"],
  improvement: ["↑", "Better"],
  no_regression: ["✓", "No regression"],
  insufficient_data: ["?", "Not enough data"],
};

export function Badge({ value }: { value: string }) {
  const [icon, label] = OUTCOMES[value] ?? ["•", value];
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap rounded border border-line px-2 py-0.5 text-xs">
      <span aria-hidden>{icon}</span>{label}
    </span>
  );
}

export function Card({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <section className="rounded-lg border border-line bg-card p-5">
      {title && <h2 className="mb-3 font-semibold">{title}</h2>}
      {children}
    </section>
  );
}

export function Problem({ text }: { text: string }) {
  return <p role="alert" className="rounded-lg border border-line bg-card p-4 text-sm"><b>Problem:</b> {text}</p>;
}
export const Loading = () => <p className="text-sm text-muted">Loading…</p>;

export function Verdicts({ rows, head = ["Before", "After"] }: { rows: Comparison[]; head?: [string, string] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm tabular-nums">
        <thead className="text-muted">
          <tr>{["Metric", ...head, "p-value", "Verdict"].map((h) => <th key={h} className="py-1.5 pr-4 font-normal">{h}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.metric} className="border-t border-line">
              <td className="py-1.5 pr-4">{METRIC_NAMES[r.metric] ?? r.metric}</td>
              <td className="pr-4">{format(r.baseline_median, r.unit)}</td>
              <td className="pr-4">{format(r.candidate_median, r.unit)}</td>
              <td className="pr-4">{r.p_value === null ? "not tested" : r.p_value < 0.001 ? "< 0.001" : r.p_value.toFixed(3)}</td>
              <td><Badge value={r.verdict} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm tabular-nums">
        <thead className="text-muted"><tr>{head.map((h) => <th key={h} className="py-1.5 pr-4 font-normal">{h}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => (
          <tr key={i} className="border-t border-line">{r.map((c, j) => <td key={j} className="py-1.5 pr-4">{c}</td>)}</tr>
        ))}</tbody>
      </table>
    </div>
  );
}
