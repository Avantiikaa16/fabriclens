import { type ReactNode, useState } from "react";
import { type Finding, type Flow, METRIC_NAMES, type Network, type Run, format, request, useApi } from "./api";
import { Card, Loading, Problem, Table } from "./ui";

const button = "rounded bg-ink px-4 py-2 text-sm font-medium text-card disabled:opacity-50";
const select = "ml-2 rounded border border-line bg-page px-2 py-1";

/** A probe that runs only when asked, because it sends real traffic. */
function useProbe<T>() {
  const [state, setState] = useState<{ busy: boolean; data?: T; error?: string }>({ busy: false });
  const run = (url: string) => {
    setState({ busy: true });
    request<T>(url).then((data) => setState({ busy: false, data }), (e: Error) => setState({ busy: false, error: e.message }));
  };
  return { ...state, run };
}

function Findings({ items, healthy }: { items: Finding[]; healthy: string }) {
  if (!items.length) return <p className="text-sm">✓ {healthy}</p>;
  return (
    <div className="space-y-4">
      {items.map((f) => (
        <div key={f.symptom} className="rounded border border-line p-4 text-sm">
          <h3 className="mb-2 font-medium">! {f.symptom}</h3>
          <dl className="grid gap-x-4 gap-y-1.5 sm:grid-cols-[9rem_1fr]">
            <dt className="text-muted">Likely cause</dt><dd>{f.probable_cause ?? f.cause} ({f.confidence} confidence)</dd>
            <dt className="text-muted">Evidence</dt><dd><ul>{f.evidence.map((e) => <li key={e} className="break-words">{e}</li>)}</ul></dd>
            <dt className="text-muted">Suggested fix</dt><dd>{f.remediation}</dd>
            {f.verification && <><dt className="text-muted">How to verify</dt><dd className="break-words">{f.verification}</dd></>}
            {f.limitations && f.limitations.length > 0 && <><dt className="text-muted">Not checked</dt><dd>{f.limitations.join("; ")}</dd></>}
          </dl>
        </div>
      ))}
    </div>
  );
}

const show = (value: unknown): ReactNode =>
  value === null ? "not observed" : Array.isArray(value) ? value.join(", ") || "none" : typeof value === "boolean" ? (value ? "yes" : "no") : String(value);
const FACTS: Record<string, string> = {
  dns_status: "DNS answer", service_exists: "Service exists", service_ports: "Service ports", ready_endpoints: "Ready backends",
  pods_matching_selector: "Pods matching the selector", target_port: "Target port", pod_listening_ports: "Ports the pod listens on",
  tcp_connect: "TCP connection", hubble_drop_reasons: "Drops recorded by Hubble",
};

function Connectivity() {
  const [source, setSource] = useState("bench-client");
  const probe = useProbe<{ observed: Record<string, unknown>; incidents: Finding[] }>();
  return (
    <Card title="Can this pod reach the server?">
      <div className="mb-4 flex flex-wrap items-center gap-4">
        <label className="text-sm">From
          <select className={select} value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="bench-client">bench-client (allowed)</option>
            <option value="outsider">outsider (should be blocked)</option>
          </select>
        </label>
        <button className={button} disabled={probe.busy} onClick={() => probe.run(`/api/k8s/diagnose/${source}`)}>{probe.busy ? "Checking…" : "Check"}</button>
      </div>
      {probe.error && <Problem text={probe.error} />}
      {probe.data && <>
        <Findings items={probe.data.incidents} healthy="Every step worked." />
        <h3 className="mb-1 mt-5 text-sm font-medium">What was observed</h3>
        <Table head={["Step", "Result"]} rows={Object.entries(FACTS).map(([k, label]) => [label, show(probe.data!.observed[k])])} />
      </>}
    </Card>
  );
}

function Performance() {
  const probe = useProbe<Run & { incidents: Finding[] }>();
  const specs = useApi<Record<string, { unit: string }>>("/api/metrics");
  const failed = Object.entries(probe.data?.errors ?? {});
  return (
    <Card title="Is the network slow or losing packets?">
      <button className={`${button} mb-4`} disabled={probe.busy} onClick={() => probe.run("/api/k8s/performance")}>{probe.busy ? "Measuring…" : "Measure now"}</button>
      {probe.error && <Problem text={probe.error} />}
      {probe.data && <>
        {failed.map(([tool, text]) => <Problem key={tool} text={`${tool} did not finish. ${text}`} />)}
        <Findings items={probe.data.incidents} healthy={failed.length ? "What could be measured is within its limits." : "Latency, loss and retransmissions are within their limits."} />
        <h3 className="mb-1 mt-5 text-sm font-medium">Measured</h3>
        <Table head={["Metric", "Value"]} rows={Object.entries(METRIC_NAMES).filter(([m]) => m in probe.data!.metrics)
          .map(([m, label]) => [label, format(probe.data!.metrics[m], specs.data?.[m]?.unit ?? "")])} />
      </>}
    </Card>
  );
}

function Flows() {
  const { data, error } = useApi<Flow[]>("/api/k8s/flows", 10000);
  return (
    <Card title="Recent traffic seen by Hubble">
      {error && <Problem text={error} />}
      {!data ? !error && <Loading /> : !data.length ? <p className="text-sm">No recent traffic.</p> :
        <Table head={["From", "To", "Protocol", "Port", "Result", "Events"]} rows={data.slice(0, 40).map((f) => [
          f.source, f.destination, f.protocol, f.reply ? "reply" : f.port ?? "none",
          f.verdict === "DROPPED" ? `✗ Dropped: ${(f.reason ?? "reason not reported").toLowerCase().replaceAll("_", " ")}` : f.verdict === "FORWARDED" ? "✓ Forwarded" : f.verdict.toLowerCase(),
          f.events])} />}
      <p className="mt-3 text-sm text-muted">Hubble counts events, not packets. Traffic between nodes is seen by both, so it appears twice in the count.</p>
    </Card>
  );
}

export function DiagnosticsPage() {
  return <div className="space-y-5"><Connectivity /><Performance /><Flows /></div>;
}

export function BgpDiagnosis() {
  const probe = useProbe<Finding[]>();
  return (
    <Card title="Find routing problems">
      <button className={`${button} mb-4`} disabled={probe.busy} onClick={() => probe.run("/api/net/diagnose")}>{probe.busy ? "Checking…" : "Diagnose"}</button>
      {probe.error && <Problem text={probe.error} />}
      {probe.data && <Findings items={probe.data} healthy="No failed session, missing route or configuration drift was found." />}
    </Card>
  );
}

export function Advertised({ routers }: { routers: string[] }) {
  const [router, setRouter] = useState(routers[0] ?? "r1");
  const { data, error } = useApi<Record<string, string[]>>(`/api/net/advertised/${router}`, 10000);
  return (
    <Card title="Advertised prefixes">
      <label className="mb-3 block text-sm">Router
        <select className={select} value={router} onChange={(e) => setRouter(e.target.value)}>{routers.map((r) => <option key={r}>{r}</option>)}</select>
      </label>
      {error && <Problem text={error} />}
      {data ? <Table head={["To neighbor", "Prefixes"]} rows={Object.entries(data).map(([peer, list]) => [peer, list.join(", ") || "none"])} /> : !error && <Loading />}
    </Card>
  );
}

export function Capture({ net }: { net: Network }) {
  const ends = net.links.flatMap(({ ends: [a, b] }) => [[a, b], [b, a]] as const);
  const [end, setEnd] = useState(ends[0]?.join("/") ?? "r1/r2");
  const [what, setWhat] = useState("bgp");
  const probe = useProbe<{ seconds: number; lines: string[]; truncated: boolean }>();
  return (
    <Card title="Packet capture">
      <div className="mb-4 flex flex-wrap items-center gap-4">
        <label className="text-sm">Link
          <select className={select} value={end} onChange={(e) => setEnd(e.target.value)}>{ends.map(([a, b]) => <option key={a + b} value={`${a}/${b}`}>{a} to {b}</option>)}</select>
        </label>
        <label className="text-sm">Packets
          <select className={select} value={what} onChange={(e) => setWhat(e.target.value)}><option value="bgp">BGP only</option><option value="all">All</option></select>
        </label>
        <button className={button} disabled={probe.busy} onClick={() => probe.run(`/api/net/capture/${end}?what=${what}`)}>{probe.busy ? "Capturing for 4 seconds…" : "Capture"}</button>
      </div>
      {probe.error && <Problem text={probe.error} />}
      {probe.data && (probe.data.lines.length
        ? <pre className="max-h-96 overflow-auto rounded border border-line p-3 text-xs">{probe.data.lines.join("\n")}{probe.data.truncated ? "\n(cut here)" : ""}</pre>
        : <p className="text-sm">No matching packets in {probe.data.seconds} seconds.</p>)}
    </Card>
  );
}
