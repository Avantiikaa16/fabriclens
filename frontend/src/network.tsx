import { useState } from "react";
import { type Capacity, type Fault, type Network, type Route, useApi } from "./api";
import { Advertised, BgpDiagnosis, Capture } from "./diagnostics";
import { Card, Loading, Problem, Table } from "./ui";

const AT: Record<string, [number, number]> = { r1: [190, 130], r2: [360, 45], r3: [360, 215], r4: [530, 130] };

function Topology({ net }: { net: Network }) {
  const state = (a: string, b: string) => net.interfaces.find((i) => i.router === a && i.peer === b)?.state;
  const session = (a: string, b: string) =>
    net.sessions.filter((s) => (s.router === a && s.peer === b) || (s.router === b && s.peer === a));
  // A link carries site traffic when either site's router currently exits through that transit router.
  const inUse = (a: string, b: string) => {
    const transit = net.exits[a] ? b : a, edge = net.exits[a] ? a : b;
    const from = Object.keys(net.exits);
    return net.exits[edge]?.includes(transit) || from.some((r) => r !== edge && net.exits[r]?.includes(transit));
  };
  return (
    <svg viewBox="0 0 720 262" className="w-full max-w-3xl" role="img"
      aria-label="Topology: r1 connects to r4 through r2 and through r3. Details are in the tables below.">
      {Object.entries(net.routers).filter(([, r]) => r.host).map(([name, r]) => {
        const [x, y] = AT[name] ?? [0, 0];
        const hx = name === "r1" ? 45 : 675;
        return (
          <g key={name}>
            <line x1={x} y1={y} x2={hx} y2={y} stroke="var(--axis)" strokeWidth="2" />
            <rect x={hx - 32} y={y - 18} width="64" height="36" rx="4" fill="var(--card)" stroke="var(--axis)" />
            <text x={hx} y={y + 4} textAnchor="middle" fontSize="12" fill="var(--ink)">host {r.host}</text>
          </g>
        );
      })}
      {net.links.map(({ ends: [a, b], mbit, delay_ms }) => {
        const [x1, y1] = AT[a] ?? [0, 0], [x2, y2] = AT[b] ?? [0, 0];
        const up = state(a, b) === "UP" && state(b, a) === "UP";
        const ok = up && session(a, b).every((s) => s.state === "Established");
        const used = ok && inUse(a, b);
        const above = (y1 + y2) / 2 < 130;
        return (
          <g key={a + b}>
            <line x1={x1} y1={y1} x2={x2} y2={y2} stroke={used ? "var(--s1)" : "var(--axis)"} strokeWidth={used ? 5 : 2} strokeDasharray={ok ? undefined : "4 6"} />
            <text x={(x1 + x2) / 2 + (x1 + x2 < 720 ? -14 : 14)} y={(y1 + y2) / 2 + (above ? -10 : 22)} fontSize="12" fill="var(--ink)" textAnchor={x1 + x2 < 720 ? "end" : "start"}>
              {mbit} Mbit/s, {delay_ms} ms{ok ? "" : up ? ", no session" : ", down"}
            </text>
          </g>
        );
      })}
      {Object.entries(net.routers).map(([name, r]) => {
        const [x, y] = AT[name] ?? [0, 0];
        return (
          <g key={name}>
            <rect x={x - 38} y={y - 24} width="76" height="48" rx="6" fill="var(--card)" stroke="var(--ink)" />
            <text x={x} y={y - 3} textAnchor="middle" fontSize="14" fontWeight="600" fill="var(--ink)">{name}</text>
            <text x={x} y={y + 14} textAnchor="middle" fontSize="11" fill="var(--muted)">AS {r.asn}</text>
          </g>
        );
      })}
    </svg>
  );
}

function Routes({ routers }: { routers: string[] }) {
  const [router, setRouter] = useState(routers[0] ?? "r1");
  const { data, error } = useApi<Route[]>(`/api/net/routes/${router}`, 10000);
  return (
    <Card title="Routing table">
      <label className="mb-3 block text-sm">Router
        <select value={router} onChange={(e) => setRouter(e.target.value)} className="ml-2 rounded border border-line bg-page px-2 py-1">
          {routers.map((r) => <option key={r}>{r}</option>)}
        </select>
      </label>
      {error && <Problem text={error} />}
      {data ? <Table head={["Prefix", "Learned from", "AS path", "Preference", "In use"]}
        rows={data.map((r) => [r.prefix, r.via, r.as_path || "own", r.local_pref ?? "default", r.used ? "✓" : ""])} /> : !error && <Loading />}
    </Card>
  );
}

export function NetworkPage() {
  const { data: net, error } = useApi<Network>("/api/net", 5000);
  const checks = useApi<{ check: string; ok: boolean; evidence: string }[]>("/api/net/checks", 30000);
  if (!net) return error ? <Problem text={error} /> : <Loading />;
  const failed = checks.data?.filter((c) => !c.ok).length;
  return (
    <div className="space-y-5">
      {error && <Problem text={`This page may be out of date. ${error}`} />}
      <Card title="Topology, live">
        <Topology net={net} />
        <p className="mt-2 text-sm text-muted">Thick lines carry traffic between the two hosts. Link speeds and delays are set by the lab.</p>
      </Card>
      <Card title="Checks against the intended design">
        {checks.error && <Problem text={checks.error} />}
        {checks.data ? <>
          <p className="mb-2 text-sm">{failed ? `${failed} of ${checks.data.length} checks failed.` : `All ${checks.data.length} checks passed.`}</p>
          <Table head={["Check", "Result", "Evidence"]} rows={checks.data.map((c) => [c.check, c.ok ? "✓ Passed" : "✗ Failed", c.evidence])} />
        </> : !checks.error && <Loading />}
      </Card>
      <BgpDiagnosis />
      <Card title="BGP sessions">
        <Table head={["Router", "Neighbor", "Family", "State", "Up for", "Prefixes received", "Prefixes sent"]}
          rows={net.sessions.map((s) => [s.router, `${s.peer} (AS ${s.asn})`, s.family, s.state === "Established" ? "✓ Established" : `! ${s.state}`, s.uptime, s.received ?? "not reported", s.sent ?? "not reported"])} />
      </Card>
      <Routes routers={Object.keys(net.routers)} />
      <Advertised routers={Object.keys(net.routers)} />
      <Card title="Interfaces">
        <Table head={["Router", "To", "State", "Sent", "Received", "Drops", "Errors"]}
          rows={net.interfaces.map((i) => [i.router, i.peer, i.state, `${(i.tx_bytes / 1e6).toFixed(1)} MB`, `${(i.rx_bytes / 1e6).toFixed(1)} MB`, i.drops, i.errors])} />
      </Card>
      <Capture net={net} />
    </div>
  );
}

const FAULTS: Record<string, string> = {
  "link-down": "Link goes down", withdraw: "Routes withdrawn", silent: "Silent packet loss", "silent-bfd": "Silent loss, with BFD",
};

/** One bar per item on a shared linear scale; the value is always written beside the bar. */
function Bars({ items, max }: { items: { label: string; value: number; text: string }[]; max: number }) {
  return (
    <div className="space-y-2">
      {items.map((i) => (
        <div key={i.label} className="grid grid-cols-[9rem_1fr] items-center gap-3 text-sm sm:grid-cols-[12rem_1fr]" title={`${i.label}: ${i.text}`}>
          <span>{i.label}</span>
          <span className="flex items-center gap-2">
            <span className="h-4 rounded-r" style={{ width: `${Math.min(75, (i.value / max) * 75)}%`, minWidth: 2, background: "var(--s1)" }} />
            <span className="whitespace-nowrap tabular-nums">{i.text}</span>
          </span>
        </div>
      ))}
    </div>
  );
}

export function FailoverResult({ faults }: { faults: Fault[] }) {
  return (
    <>
      <Card title="How long traffic stopped when the main path failed (median)">
        <Bars max={Math.max(...faults.map((f) => f.median_outage_ms), 1)}
          items={faults.map((f) => ({ label: FAULTS[f.fault] ?? f.fault, value: f.median_outage_ms, text: `${Math.round(f.median_outage_ms).toLocaleString("en")} ms` }))} />
      </Card>
      <Card title="Every trial">
        <Table head={["Failure", "What happens", "Outage per trial", "Path", "Recovered"]} rows={faults.map((f) => [
          FAULTS[f.fault] ?? f.fault, f.description, f.trials.map((t) => Math.round(t.outage_ms)).join(", ") + " ms",
          `${f.trials[0]?.exit_before.join(", ")} → ${f.trials[0]?.exit_after.join(", ")}`,
          `${f.trials.filter((t) => t.recovered).length} of ${f.trials.length}`])} />
      </Card>
    </>
  );
}

const percent = (x: number) => `${Math.round(x * 100)}%`;
const months = (m: number | null) => (m === null ? "never, without growth" : m === 0 ? "already exceeded" : `${m.toFixed(1)} months`);

export function CapacityResult({ d }: { d: Capacity }) {
  const a = d.assumptions;
  const use = (x: number) => percent(x) + (x > a.threshold_pct / 100 ? ", congested" : "");
  return (
    <>
      <Card title="Recommendations">
        <ul className="list-disc space-y-1 pl-5 text-sm">{d.recommendations.map((r) => <li key={r}>{r}</li>)}</ul>
        <p className="mt-3 text-sm text-muted">
          Assumed, not measured: demand of {a.demand_mbit} Mbit/s today, growing {a.growth_pct_per_month}% a month. A link counts as congested above {a.threshold_pct}%.
        </p>
      </Card>
      <Card title="How long each routing option lasts">
        <Table head={["Routing", "First link to fill", "Most demand it can carry", "Time left"]}
          rows={[...Object.entries(d.options).map(([n, o]) => [n, o.bottleneck, `${o.max_demand_mbit} Mbit/s`, months(o.months_left)]),
            ["If one path fails", d.failure.weakest_path.join(", "), `${d.failure.max_demand_mbit} Mbit/s`, months(d.failure.months_left)]]} />
      </Card>
      {Object.entries(d.options).map(([name, o]) => (
        <Card key={name} title={name}>
          <h3 className="mb-2 text-sm font-medium">Projected link use: today, then in {a.horizon_months} months</h3>
          <Bars max={Math.max(1, ...Object.values(d.options).flatMap((x) => Object.values(x.use_at_horizon)))}
            items={Object.keys(o.use_now).flatMap((l) => [
              { label: `${l} today`, value: o.use_now[l]!, text: use(o.use_now[l]!) },
              { label: `${l} later`, value: o.use_at_horizon[l]!, text: use(o.use_at_horizon[l]!) }])} />
          <h3 className="mb-1 mt-5 text-sm font-medium">Measured traffic</h3>
          <Table head={["Offered", "Delivered", "Loss", ...d.links.map((l) => `${l.name} (${l.mbit})`)]}
            rows={o.measured.map((m) => [`${m.offered_mbit} Mbit/s`, `${m.delivered_mbit} Mbit/s`, `${m.loss_pct}%`, ...d.links.map((l) => m.links[l.name] ?? "not measured")])} />
        </Card>
      ))}
    </>
  );
}

export function HardwarePage() {
  const { data, error } = useApi<{ feature: string; available: boolean; evidence: string }[]>("/api/hardware");
  if (error) return <Problem text={error} />;
  if (!data) return <Loading />;
  return (
    <Card title="What this machine can test">
      <Table head={["Feature", "Available", "Evidence"]} rows={data.map((f) => [f.feature, f.available ? "✓ Yes" : "No", f.evidence])} />
      <p className="mt-3 text-sm text-muted">
        Features marked “No” are documented only and have not been tested. Distributed PyTorch results over TCP are under Investigations.
      </p>
    </Card>
  );
}
