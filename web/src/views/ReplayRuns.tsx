import { useState } from "react";
import { get } from "../api";
import { useAsync } from "../lib/hooks";

interface Summary {
  pass: number;
  graded: number;
  error: number;
  timeout: number;
  trials: number;
  success_rate: number | null;
  median_latency_ms: number | null;
  known_cost_usd: number | null;
  cost_samples: number;
}
interface Run {
  id: string;
  adapter: string;
  started_at: string;
  instruction: string | null;
  target: string | null;
  summary: Record<string, Summary>;
  comparison: Record<string, number> | null;
}
interface Detail extends Run {
  image: string | null;
  adapter_hash: string;
  tasks: Record<string, string>;
  trials: Array<{ task_id: string; attempt: number; variant: string; status: string; detail: string }>;
}

function Details({ id }: { id: string }) {
  const { data, error } = useAsync((signal) => get<Detail>("/replay/runs/" + id, {}, signal), [id]);
  if (!data) return <p>{error?.message || "Reading trial results…"}</p>;
  return (
    <div className="rp-trials">
      {data.trials.map((t) => (
        <div key={t.task_id + t.variant + t.attempt}>
          <strong data-status={t.status}>{t.status}</strong>
          <code>{t.task_id}</code>
          <span>
            {t.variant} #{t.attempt}
          </span>
          <span>{t.detail}</span>
        </div>
      ))}
      <details>
        <summary>Reproducibility details</summary>
        <p>
          Run <code>{id}</code>
        </p>
        <p>
          Adapter <code>{data.adapter_hash}</code>
        </p>
        {data.image && (
          <p>
            Image <code>{data.image}</code>
          </p>
        )}
        {Object.entries(data.tasks).map(([task, hash]) => (
          <p key={task}>
            {task} <code>{hash}</code>
          </p>
        ))}
      </details>
    </div>
  );
}

function Results({ run }: { run: Run }) {
  const [open, setOpen] = useState(false);
  return (
    <article className="rp-run">
      <div className="rp-row">
        <h2>{run.adapter}</h2>
        <time>{new Date(run.started_at).toLocaleString()}</time>
      </div>
      {run.instruction && (
        <p>
          {run.target} · {run.instruction}
        </p>
      )}
      <table>
        <thead>
          <tr>
            {[
              "Variant",
              "Passed / graded",
              "Success",
              "Errors",
              "Timeouts",
              "Median latency",
              "Known cost",
            ].map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {Object.entries(run.summary).map(([name, s]) => (
            <tr key={name}>
              <td>{name}</td>
              <td>
                {s.pass} / {s.graded}
              </td>
              <td>{s.success_rate == null ? "—" : (100 * s.success_rate).toFixed(1) + "%"}</td>
              <td>{s.error}</td>
              <td>{s.timeout}</td>
              <td>{s.median_latency_ms == null ? "—" : s.median_latency_ms + " ms"}</td>
              <td>
                {s.known_cost_usd == null
                  ? "Unknown"
                  : "$" + s.known_cost_usd.toFixed(6) + " (" + s.cost_samples + "/" + s.trials + ")"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {run.comparison && (
        <p>
          {Object.entries(run.comparison)
            .map(([name, n]) => n + " " + name)
            .join("   ·   ")}
        </p>
      )}
      <button className="rp-link" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Hide trials" : "Inspect trials"}
      </button>
      {open && <Details id={run.id} />}
    </article>
  );
}

export function ReplayRuns() {
  const { data, error, loading, reload } = useAsync(
    (signal) => get<{ runs: Run[] }>("/replay/runs", {}, signal),
    [],
  );
  return (
    <>
      <div className="rp-row rp-toolbar">
        <span>Latest 25 local runs. Success excludes errors and timeouts.</span>
        <button disabled={loading} onClick={reload}>
          {loading ? "Loading…" : "Refresh"}
        </button>
      </div>
      {error ? (
        <p role="alert">{error.message}</p>
      ) : data?.runs.length === 0 ? (
        <section className="rp-empty">
          <h2>No eval runs yet</h2>
          <p>From the project root, run the synthetic example with a local Python container image.</p>
          <code>agent-replay run examples/replay/tasks --agent examples/replay/solver.py</code>
        </section>
      ) : (
        data?.runs.map((run) => <Results key={run.id} run={run} />)
      )}
    </>
  );
}
