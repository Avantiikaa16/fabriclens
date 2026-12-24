import { useCallback, useEffect, useState } from "react";

export type Run = { time: string; metrics: Record<string, number | null>; errors: Record<string, string> };
export type Comparison = {
  metric: string; unit: string; verdict: string;
  baseline_median: number | null; candidate_median: number | null; p_value: number | null;
};
export type Change = { path: string; before: string | number | null; after: string | number | null };
export type Test = { outcome: string; explanation: string; reproduction: Comparison[]; recovery: Comparison[]; shares?: { applied: Record<string, number | null> } };
export type Suspect = { tested: boolean; result?: Test; hypothesis: { change: Change; mechanism: string; score: number } };
export type Conclusion = { text: string; confirmed: string[]; confirmed_together?: string[] };
export type Impairment = { delay_ms: number; jitter_ms: number; loss_pct: number; rate_mbit: number };
export type Summary = {
  id: string; kind: string; outcome: string | null;
  workload: string | null; impairment: Impairment | null; conclusion: Conclusion | null; approval: string | null;
};
export type Detail = Partial<Test> & {
  id: string; stages: Record<string, Run[]>;
  symptoms?: string[]; detection?: Comparison[]; changes?: Change[]; suspects?: Suspect[];
  changes_without_a_rule?: string[]; conclusion?: Conclusion; impairment?: Impairment;
  verification?: Comparison[]; options?: Record<string, { comparison: Comparison[] }>;
  approval?: { recommendation: string; change: string[]; requirements: { text: string; met: boolean }[] };
  report?: string; faults?: Fault[]; workload?: string; comparison?: Comparison[];
  combination?: { paths: string[]; result: Test };
};
export type Finding = {
  symptom: string; evidence: string[]; confidence: string; remediation: string;
  probable_cause?: string; cause?: string; limitations?: string[]; verification?: string;
};
export type Flow = {
  source: string; destination: string; protocol: string; port: number | null; reply: boolean;
  verdict: string; reason: string | null; events: number;
};
export type Fault = {
  fault: string; description: string; median_outage_ms: number;
  trials: { outage_ms: number; exit_before: string[]; exit_after: string[]; recovered: boolean }[];
};
export type Network = {
  routers: Record<string, { asn: number; host: string | null }>;
  links: { ends: [string, string]; mbit: number; delay_ms: number }[];
  interfaces: { router: string; peer: string; state: string; tx_bytes: number; rx_bytes: number; drops: number; errors: number }[];
  sessions: { router: string; peer: string; family: string; asn: number; state: string; uptime: string; received: number; sent: number }[];
  exits: Record<string, string[]>;
};
export type Route = { prefix: string; via: string; as_path: string; local_pref: number | null; used: boolean };
export type Capacity = {
  assumptions: { demand_mbit: number; growth_pct_per_month: number; threshold_pct: number; horizon_months: number };
  links: { name: string; mbit: number }[];
  options: Record<string, {
    bottleneck: string; max_demand_mbit: number; months_left: number | null;
    use_now: Record<string, number>; use_at_horizon: Record<string, number>;
    measured: { offered_mbit: number; delivered_mbit: number; loss_pct: number; links: Record<string, number> }[];
  }>;
  demand_at_horizon_mbit: number;
  failure: { weakest_path: string[]; max_demand_mbit: number; months_left: number | null };
  recommendations: string[];
};
export type Cluster = {
  nodes: { name: string; ready: boolean }[];
  pods: { name: string; node: string; ready: boolean }[];
  encryption: boolean; impaired: boolean;
};
export type RunState = { status: string; kind?: string; started?: number; log: string[]; result?: string | null };

export async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    throw new Error(
      typeof detail === "string" ? detail
        : Array.isArray(detail) ? detail.map((d: { msg: string }) => d.msg).join(". ")
          : `The server answered with status ${response.status}.`,
    );
  }
  return body as T;
}

export function useApi<T>(url: string, refreshMs = 0) {
  const [state, setState] = useState<{ url: string; data?: T; error?: string }>({ url });
  const load = useCallback(() => {
    request<T>(url).then(
      (data) => setState({ url, data }),
      (e: Error) => setState((old) => ({ url, data: old.url === url ? old.data : undefined, error: e.message })),
    );
  }, [url]);
  useEffect(() => {
    load();
    if (!refreshMs) return;
    const timer = setInterval(load, refreshMs);
    return () => clearInterval(timer);
  }, [load, refreshMs]);
  const current = state.url === url ? state : { url };
  return { data: current.data, error: current.error, reload: load };
}

export const METRIC_NAMES: Record<string, string> = {
  allreduce_p50_ms: "All-reduce time", ddp_step_p50_ms: "Training step time",
  tcp_throughput_bps: "TCP throughput", rtt_avg_ms: "Round-trip time",
  udp_throughput_bps: "UDP throughput", udp_jitter_ms: "UDP jitter", udp_loss_pct: "UDP loss",
  ping_loss_pct: "Ping loss", tcp_retransmits: "TCP retransmits",
  http_p50_ms: "HTTP p50", http_p99_ms: "HTTP p99",
};
const UNITS: Record<string, string> = { ms: "ms", "%": "%", segments: "segments" };

export function format(value: number | null | undefined, unit: string): string {
  if (value === null || value === undefined) return "not measured";
  const [n, u] = unit !== "bit/s" ? [value, UNITS[unit] ?? unit]
    : value < 1e9 ? [value / 1e6, "Mbit/s"] : [value / 1e9, "Gbit/s"];
  return `${n.toLocaleString("en", { maximumSignificantDigits: 3 })} ${u === "segments" && n === 1 ? "segment" : u}`;
}

export function when(id: string): string {
  const m = /(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z/.exec(id);
  if (!m) return id;
  return new Date(`${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}Z`)
    .toLocaleString("en", { dateStyle: "medium", timeStyle: "short" });
}

export function impairmentText(i: Impairment | null | undefined): string {
  if (!i) return "";
  return [
    i.delay_ms && `${i.delay_ms} ms delay`, i.jitter_ms && `${i.jitter_ms} ms jitter`,
    i.loss_pct && `${i.loss_pct}% loss`, i.rate_mbit && `${i.rate_mbit} Mbit/s limit`,
  ].filter(Boolean).join(", ");
}
