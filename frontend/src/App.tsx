import { type FormEvent, useEffect, useState } from "react";
import {
  type Capacity, type Cluster, type Comparison, type Conclusion, type Detail, METRIC_NAMES, type RunState, type Summary, type Test,
  format, impairmentText, request, useApi, when,
} from "./api";
import { DiagnosticsPage } from "./diagnostics";
import { CapacityResult, FailoverResult, HardwarePage, NetworkPage } from "./network";
import { type Row, StripChart } from "./StripChart";
import { Badge, Card, Loading, Problem, Verdicts, readable } from "./ui";

const PAGES = { "": "Overview", diagnostics: "Kubernetes diagnostics", network: "Routing network", traffic: "Failover", capacity: "Capacity", investigations: "Investigations", run: "Run a test", hardware: "AI/HPC hardware", history: "History" } as const;

const CHANGE_NAMES: Record<string, string> = {
  "cilium/enable-wireguard": "WireGuard encryption",
  "pod/trainer/resources/limits/cpu": "Training pod CPU limit",
};
const SETTINGS: Record<string, string> = {
  local_pref: "preference for routes from", prepend: "AS-path prepends towards", withdraw: "routes withdrawn from",
  multipath: "number of equal paths used", bfd: "fast failure detection (BFD)",
};
function changeName(path: string): string {
  const [area, router, setting, peer] = path.split("/");
  if (area === "routing" && setting) return [router, SETTINGS[setting] ?? setting, peer].filter(Boolean).join(" ");
  return CHANGE_NAMES[path] ?? path;
}

const WORKLOAD = (w?: string | null) => (w === "torch" ? "PyTorch training, " : "");
const proven = (c: Conclusion) => (c.confirmed.length ? c.confirmed : c.confirmed_together ?? []);

const LEGS: [string, string, string][] = [
  ["control", "Baseline", "var(--s1)"],
  ["suspect_applied", "Change applied", "var(--s2)"],
  ["suspect_reverted", "Reverted", "var(--s3)"],
];

function Charts({ rows, results }: { rows: Row[]; results: Comparison[] }) {
  return (
    <div className="grid gap-6 lg:grid-cols-2">
      {results.map((r) => (
        <StripChart key={r.metric} title={METRIC_NAMES[r.metric] ?? r.metric} metric={r.metric} unit={r.unit} rows={rows} />
      ))}
    </div>
  );
}

function legRows(d: Detail, prefix = ""): Row[] {
  return LEGS.map(([key, label, color]) => ({ label, color, runs: d.stages[prefix + key] ?? [] }));
}

/** How much of the incident a cleared change could still explain. */
function clearedNote(test: Test): string {
  const shares = Object.values(test.shares?.applied ?? {});
  if (test.outcome !== "not_reproduced" || !shares.length || !shares.every((s) => typeof s === "number")) return "";
  return ` It can account for at most ${Math.ceil(Math.max(0, ...(shares as number[])) * 100)}% of the incident.`;
}

function Tested({ d, test, prefix, applied }: { d: Detail; test: Test; prefix: string; applied: string }) {
  return (
    <>
      <p className="mb-4 flex flex-wrap items-center gap-3 text-sm"><Badge value={test.outcome} />{readable(test.explanation)}{clearedNote(test)}</p>
      <Charts rows={legRows(d, prefix)} results={test.reproduction} />
      <h3 className="mb-1 mt-5 text-sm font-medium">{applied}</h3>
      <Verdicts rows={test.reproduction} />
      <h3 className="mb-1 mt-5 text-sm font-medium">After reverting</h3>
      <Verdicts rows={test.recovery} />
    </>
  );
}

function Paths({ d }: { d: Detail }) {
  return (
    <Card title="Same node compared with different nodes">
      <Charts results={d.comparison!} rows={[
        { label: "Same node", color: "var(--s1)", runs: d.stages.same_node ?? [] },
        { label: "Different nodes", color: "var(--s2)", runs: d.stages.cross_node ?? [] }]} />
      <div className="mt-4"><Verdicts rows={d.comparison!} head={["Same node", "Different nodes"]} /></div>
      <p className="mt-3 text-sm text-muted">Both “nodes” are containers on this computer, so this shows the cost of the overlay network, not of a physical link.</p>
    </Card>
  );
}

function Incident({ d }: { d: Detail }) {
  const detection = d.detection ?? [];
  const symptoms = detection.filter((c) => d.symptoms?.includes(c.metric));
  return (
    <>
      <Card title="Conclusion">
        <p className="text-lg">{d.conclusion?.confirmed.length
          ? `Confirmed cause: ${d.conclusion.confirmed.map(changeName).join(", ")}. Reverting it restored performance.`
          : d.conclusion?.confirmed_together?.length
            ? `No single change explains every symptom, but these together do: ${d.conclusion.confirmed_together.map(changeName).join(", ")}. Reverting them restored performance.`
            : d.conclusion?.text}</p>
      </Card>
      {d.approval && (
        <Card title={d.approval.recommendation === "approve" ? "Recommendation: approve the fix" : "Recommendation: do not approve"}>
          <ul className="space-y-1 text-sm">
            {d.approval.requirements.map((r) => <li key={r.text}>{r.met ? "✓" : "✗ Not met:"} {r.text}</li>)}
          </ul>
          <p className="mt-3 text-sm text-muted">This is advice from the test results. A person makes the decision.</p>
        </Card>
      )}
      <Card title="1. What got worse">
        <Charts results={symptoms} rows={[
          { label: "Healthy", color: "var(--s1)", runs: d.stages.healthy ?? [] },
          { label: "Incident", color: "var(--s2)", runs: d.stages.degraded ?? [] },
        ]} />
        <div className="mt-4"><Verdicts rows={detection} /></div>
      </Card>
      <Card title="2. What changed">
        <ul className="space-y-1 text-sm">
          {d.changes?.map((c) => (
            <li key={c.path}>
              {changeName(c.path)}: {c.before ?? "not set"} → <b>{c.after ?? "not set"}</b>
              {d.changes_without_a_rule?.includes(c.path) && <span className="text-muted"> (no known link to these symptoms)</span>}
            </li>
          ))}
        </ul>
      </Card>
      {d.suspects?.map((s, i) => (
        <Card key={s.hypothesis.change.path} title={`${i + 3}. Suspect: ${changeName(s.hypothesis.change.path)}`}>
          <p className="mb-3 text-sm text-muted">{s.hypothesis.mechanism}</p>
          {s.result ? <Tested d={d} test={s.result} prefix={`${s.hypothesis.change.path}:`} applied="Applying only this change" />
            : <p className="text-sm">Not tested: FabricLens cannot apply this change by itself.</p>}
        </Card>
      ))}
      {d.combination && (
        <Card title={`Together: ${d.combination.paths.map(changeName).join(" and ")}`}>
          <p className="mb-3 text-sm text-muted">Tested because no single change explained every symptom.</p>
          <Tested d={d} test={d.combination.result} prefix="combination:" applied="Applying both" />
        </Card>
      )}
      {d.verification && (
        <Card title="Fix check: only the cause reverted, other changes left in place"><Verdicts rows={d.verification} /></Card>
      )}
      {d.options && (
        <Card title="Alternative routing, compared with the healthy network">
          {Object.entries(d.options).map(([name, o]) => (
            <div key={name} className="mb-5 last:mb-0"><h3 className="mb-1 text-sm font-medium">{name}</h3><Verdicts rows={o.comparison} /></div>
          ))}
        </Card>
      )}
    </>
  );
}

function Experiment({ d }: { d: Detail }) {
  return (
    <Card title={`${WORKLOAD(d.workload)}added on purpose: ${impairmentText(d.impairment)}`}>
      <p className="mb-4 flex flex-wrap items-center gap-3 text-sm"><Badge value={d.outcome!} />{readable(d.explanation)}</p>
      <Charts rows={legRows(d)} results={d.reproduction!} />
      <h3 className="mb-1 mt-5 text-sm font-medium">While applied</h3>
      <Verdicts rows={d.reproduction!} />
      <h3 className="mb-1 mt-5 text-sm font-medium">After removal</h3>
      <Verdicts rows={d.recovery!} />
    </Card>
  );
}

function Bench({ d }: { d: Detail }) {
  const { data: specs } = useApi<Record<string, { unit: string }>>("/api/metrics");
  const runs = d.stages.bench ?? [];
  const names = Object.keys(METRIC_NAMES).filter((m) => runs.some((r) => typeof r.metrics[m] === "number"));
  if (!specs) return <Loading />;
  return (
    <Card title="Measured runs">
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm tabular-nums">
          <thead className="text-muted"><tr><th className="py-1.5 pr-4 font-normal">Run</th>
            {names.map((n) => <th key={n} className="pr-4 font-normal">{METRIC_NAMES[n]}</th>)}</tr></thead>
          <tbody>{runs.map((r, i) => (
            <tr key={i} className="border-t border-line"><td className="py-1.5 pr-4">{i + 1}</td>
              {names.map((n) => <td key={n} className="pr-4">{format(r.metrics[n], specs[n]?.unit ?? "")}</td>)}</tr>
          ))}</tbody>
        </table>
      </div>
    </Card>
  );
}

const isCapacity = (d: unknown): d is Capacity => typeof d === "object" && d !== null && "assumptions" in d;

function Result({ id }: { id: string }) {
  const { data: d, error } = useApi<Detail>(`/api/results/${encodeURIComponent(id)}`);
  if (error) return <Problem text={error} />;
  if (!d) return <Loading />;
  return (
    <div className="space-y-5">
      <p className="text-sm text-muted">
        Measured {when(id)}.{" "}
        {!d.faults && !isCapacity(d) && <>
          Each dot is one run and each bar is a median.{" "}
          <a className="text-accent underline" href={`/api/results/${id}/csv`}>Download CSV</a>{" "}
        </>}
        {d.report && <a className="text-accent underline" download={`${id}.md`} href={`data:text/markdown;charset=utf-8,${encodeURIComponent(d.report)}`}>Download report</a>}
      </p>
      {d.faults ? <FailoverResult faults={d.faults} /> : isCapacity(d) ? <CapacityResult d={d} /> : d.suspects ? <Incident d={d} /> : d.reproduction ? <Experiment d={d} /> : d.comparison ? <Paths d={d} /> : <Bench d={d} />}
    </div>
  );
}

function summaryText(r: Summary): string {
  if (r.kind === "incident") return "Staged Kubernetes incident";
  if (r.kind === "routing") return "Staged routing incident";
  if (r.kind === "failover") return "Failover test";
  if (r.kind === "capacity") return "Capacity study";
  if (r.kind === "experiment") return WORKLOAD(r.workload) + impairmentText(r.impairment);
  if (r.kind === "paths") return "Same node vs different nodes";
  return "Benchmark";
}

function ResultList({ results }: { results: Summary[] }) {
  if (!results.length) return <p className="text-sm">No results yet. <a className="text-accent underline" href="#run">Run a test</a> to create one.</p>;
  return (
    <ul>
      {results.map((r) => (
        <li key={r.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-line py-2.5 text-sm first:border-0">
          <a className="min-w-40 text-accent underline" href={`#result/${r.id}`}>{summaryText(r)}</a>
          <span className="text-muted">{when(r.id)}</span>
          {r.outcome && <Badge value={r.outcome} />}
          {r.conclusion && <Badge value={proven(r.conclusion).length ? "confirmed_and_recovered" : "inconclusive"} />}
        </li>
      ))}
    </ul>
  );
}

function Overview() {
  const cluster = useApi<Cluster>("/api/cluster", 15000);
  const results = useApi<Summary[]>("/api/results");
  const c = cluster.data;
  return (
    <div className="space-y-5">
      {cluster.error && <Problem text={cluster.error} />}
      <Card title="Lab cluster, live">
        {!c ? (cluster.error ? <p className="text-sm">No live data.</p> : <Loading />) : (
          <>
            <p className="mb-4 text-sm">Encryption is <b>{c.encryption ? "on" : "off"}</b>. Network impairment is <b>{c.impaired ? "active" : "off"}</b>.</p>
            <div className="grid gap-3 sm:grid-cols-3">
              {c.nodes.map((n) => (
                <div key={n.name} className="rounded border border-line p-3 text-sm">
                  <p className="font-medium">{n.name.replace("fabriclens-", "")}</p>
                  <p className="text-muted">{n.ready ? "✓ Ready" : "! Not ready"}</p>
                  <ul className="mt-2 space-y-1">
                    {c.pods.filter((p) => p.node === n.name).map((p) => <li key={p.name}>{p.ready ? "✓" : "!"} {p.name}</li>)}
                  </ul>
                </div>
              ))}
            </div>
          </>
        )}
      </Card>
      <Card title="Latest results">
        {results.error ? <Problem text={results.error} /> : results.data ? <ResultList results={results.data.slice(0, 5)} /> : <Loading />}
      </Card>
    </div>
  );
}

/** The newest result of the given kinds, with links to the older ones. */
function Latest({ kinds, empty }: { kinds: string[]; empty: string }) {
  const { data, error } = useApi<Summary[]>("/api/results");
  if (error) return <Problem text={error} />;
  if (!data) return <Loading />;
  const [latest, ...older] = data.filter((r) => kinds.includes(r.kind));
  if (!latest) return <Card><p className="text-sm">{empty} <a className="text-accent underline" href="#run">Run one</a>.</p></Card>;
  return (
    <div className="space-y-5">
      <Result id={latest.id} />
      {older.length > 0 && <Card title="Earlier"><ResultList results={older} /></Card>}
    </div>
  );
}

const DURATION: Record<string, string> = {
  incident: "Takes about 40 minutes with 7 runs.", routing: "Takes about 7 minutes with 5 runs.",
  failover: "Takes about 5 minutes with 5 trials.", capacity: "Takes about a minute.",
};

function RunPage() {
  const { data: state, error: loadError, reload } = useApi<RunState>("/api/run", 2000);
  const [kind, setKind] = useState("experiment");
  const [error, setError] = useState("");
  const busy = state?.status === "running";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = Object.fromEntries([...new FormData(event.currentTarget)].map(([k, v]) => [k, k === "kind" || k === "workload" ? v : Number(v)]));
    setError("");
    try {
      await request("/api/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(fields) });
    } catch (e) {
      setError((e as Error).message);
    }
    reload();
  }
  const number = (name: string, label: string, value: number, min: number, max: number) => (
    <label className="text-sm">{label}
      <input className="mt-1 block w-full rounded border border-line bg-page px-2 py-1.5" type="number" step="any" name={name} defaultValue={value} min={min} max={max} required />
    </label>
  );
  return (
    <div className="space-y-5">
      <Card title="Run a real test on the lab">
        <form onSubmit={submit} className="space-y-4">
          <label className="block max-w-md text-sm">Test
            <select name="kind" value={kind} onChange={(e) => setKind(e.target.value)} className="mt-1 block w-full rounded border border-line bg-page px-2 py-1.5">
              <option value="experiment">Failure experiment: slow the network, then undo it</option>
              <option value="bench">Benchmark: measure the network as it is</option>
              <option value="paths">Same node vs different nodes: compare the two paths</option>
              <option value="incident">Kubernetes investigation: stage an incident and find the cause</option>
              <option value="routing">Routing investigation: stage a bad BGP change and find the cause</option>
              <option value="failover">Failover: break the main path and time the recovery</option>
              <option value="capacity">Capacity: measure link use and project growth</option>
            </select>
          </label>
          <div key={kind} className="grid max-w-3xl gap-4 sm:grid-cols-3">
            {kind !== "capacity" && number("runs", kind === "failover" ? "Trials per failure" : "Runs per stage", kind === "incident" ? 7 : 5, kind === "failover" ? 1 : 5, kind === "failover" ? 20 : 30)}
            {kind === "capacity" && <>
              {number("demand", "Current demand to assume (Mbit/s)", 50, 1, 100000)}
              {number("growth", "Growth to assume (% per month)", 5, 0, 100)}
            </>}
            {kind === "experiment" && <>
              <label className="text-sm">Measure
                <select name="workload" className="mt-1 block w-full rounded border border-line bg-page px-2 py-1.5"><option value="bench">Network tools</option><option value="torch">PyTorch training</option></select>
              </label>
              {number("delay_ms", "Delay (ms)", 10, 0, 1000)}
              {number("jitter_ms", "Jitter (ms)", 0, 0, 500)}
              {number("loss_pct", "Packet loss (%)", 0, 0, 50)}
              {number("rate_mbit", "Bandwidth limit (Mbit/s, 0 for none)", 0, 0, 100000)}
            </>}
          </div>
          {DURATION[kind] && <p className="text-sm text-muted">{DURATION[kind]} Keep the computer awake and idle.</p>}
          <button disabled={busy} className="rounded bg-ink px-4 py-2 text-sm font-medium text-card disabled:opacity-50">{busy ? "A test is running…" : "Start"}</button>
        </form>
      </Card>
      {(error || loadError) && <Problem text={error || loadError!} />}
      {state && state.status !== "idle" && (
        <Card title={{ running: "Running", finished: "Finished", failed: "The test failed", timed_out: "The test ran out of time" }[state.status] ?? state.status}>
          {state.status === "finished" && <p className="mb-3 text-sm"><a className="text-accent underline" href={`#result/${state.result}`}>Open the result</a></p>}
          <pre className="max-h-72 overflow-auto whitespace-pre-wrap text-xs text-muted">{state.log.join("\n") || "Waiting for the first measurement…"}</pre>
        </Card>
      )}
    </div>
  );
}

function History() {
  const { data, error } = useApi<Summary[]>("/api/results");
  const [pair, setPair] = useState<[string, string]>(["", ""]);
  const [rows, setRows] = useState<Comparison[] | null>(null);
  const [problem, setProblem] = useState("");
  if (error) return <Problem text={error} />;
  if (!data) return <Loading />;
  const benches = data.filter((r) => r.kind === "bench");
  const pick = (i: 0 | 1, label: string) => (
    <label className="text-sm">{label}
      <select value={pair[i]} className="mt-1 block rounded border border-line bg-page px-2 py-1.5"
        onChange={(e) => { setPair(i ? [pair[0], e.target.value] : [e.target.value, pair[1]]); setRows(null); }}>
        <option value="">Choose…</option>
        {benches.map((b) => <option key={b.id} value={b.id}>{when(b.id)}</option>)}
      </select>
    </label>
  );
  async function run() {
    setProblem("");
    try {
      setRows(await request<Comparison[]>(`/api/compare?baseline=${pair[0]}&candidate=${pair[1]}`));
    } catch (e) {
      setRows(null);
      setProblem((e as Error).message);
    }
  }
  return (
    <div className="space-y-5">
      <Card title="All results"><ResultList results={data} /></Card>
      <Card title="Compare two benchmarks">
        {benches.length < 2 ? <p className="text-sm">Comparing needs two benchmark results. There {benches.length ? "is one" : "are none"} so far.</p> : (
          <div className="flex flex-wrap items-end gap-4">
            {pick(0, "Before")}{pick(1, "After")}
            <button onClick={run} disabled={!pair[0] || !pair[1] || pair[0] === pair[1]} className="rounded bg-ink px-4 py-2 text-sm font-medium text-card disabled:opacity-50">Compare</button>
          </div>
        )}
        {problem && <div className="mt-4"><Problem text={problem} /></div>}
        {rows && <div className="mt-4"><Verdicts rows={rows} /></div>}
      </Card>
    </div>
  );
}

function useHash(): string {
  const [hash, setHash] = useState(location.hash.slice(1));
  useEffect(() => {
    const update = () => { setHash(location.hash.slice(1)); scrollTo(0, 0); };
    addEventListener("hashchange", update);
    return () => removeEventListener("hashchange", update);
  }, []);
  return hash;
}

export function App() {
  const hash = useHash();
  const id = hash.startsWith("result/") ? hash.slice(7) : null;
  const page = hash in PAGES ? (hash as keyof typeof PAGES) : "";
  return (
    <div className="mx-auto max-w-6xl px-5 py-6">
      <header className="mb-6 flex flex-wrap items-baseline gap-x-8 gap-y-2">
        <span className="text-lg font-semibold">FabricLens</span>
        <nav className="flex flex-wrap gap-5 text-sm">
          {Object.entries(PAGES).map(([key, label]) => (
            <a key={key} href={`#${key}`} aria-current={!id && key === page ? "page" : undefined}
              className="py-1 text-muted aria-[current=page]:font-medium aria-[current=page]:text-ink">{label}</a>
          ))}
        </nav>
      </header>
      <main>
        <h1 className="mb-4 text-2xl font-semibold">{id ? "Result" : PAGES[page]}</h1>
        {id ? <Result key={id} id={id} /> : { "": <Overview />, network: <NetworkPage />, diagnostics: <DiagnosticsPage />, hardware: <HardwarePage />, run: <RunPage />, history: <History />,
          traffic: <Latest kinds={["failover"]} empty="No failover test has been run yet." />,
          capacity: <Latest kinds={["capacity"]} empty="No capacity study has been run yet." />,
          investigations: <Latest kinds={["incident", "routing"]} empty="No investigation has been run yet." />,
        }[page]}
      </main>
    </div>
  );
}
