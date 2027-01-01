import { get } from "../api";
import { useAsync } from "../lib/hooks";
import { sessionHref } from "../lib/router";
import { runHref } from "./ReplayRuns";

interface Arm {
  pass: number;
  graded: number;
}
interface Fix {
  id: string;
  title: string;
  root_cause: string;
  expected: string;
  guard: string;
  incidents: number;
  sessions: number;
  evidence: Array<{ session_id: string; seq: number }>;
  diff: string;
  status: "open" | "applied" | "changed" | "file not found";
  replaces?: Array<{ id: string; title: string }>;
  result: { id: string; adapter: string; summary: Record<string, Arm> } | null;
}

function Diff({ text }: { text: string }) {
  return (
    <pre className="rp-diff" dir="auto">
      {text
        .trimEnd()
        .split("\n")
        .map((line, i) => (
          <span key={i} data-line={/^(---|\+\+\+|@@)/.test(line) ? "head" : line[0]}>
            {line + "\n"}
          </span>
        ))}
    </pre>
  );
}

const STATUS = {
  applied: "Already in the file",
  changed: "Outdated: the file has changed since",
  "file not found": "The file is not on this machine",
};

function Card({ fix }: { fix: Fix }) {
  const before = fix.result?.summary.baseline;
  const after = fix.result?.summary.proposed;
  return (
    <article className="rp-run">
      <div className="rp-row">
        <h2>{fix.title}</h2>
        <span className="rp-tags">
          {fix.incidents} {fix.incidents === 1 ? "incident" : "incidents"} in {fix.sessions}{" "}
          {fix.sessions === 1 ? "session" : "sessions"}
        </span>
      </div>
      {fix.status !== "open" && (
        <p>
          <strong>{STATUS[fix.status]}</strong>
        </p>
      )}
      <p>{fix.root_cause}</p>
      <Diff text={fix.diff} />
      <dl>
        <dt>Expected</dt>
        <dd>{fix.expected}</dd>
        {fix.guard && (
          <>
            <dt>Must stay</dt>
            <dd>{fix.guard}</dd>
          </>
        )}
        <dt>Evidence</dt>
        <dd className="rp-links">
          {fix.evidence.map((e, i) => (
            <a key={e.session_id + e.seq} href={sessionHref(e.session_id, { seq: e.seq })}>
              Turn {i + 1}
            </a>
          ))}
        </dd>
        {!!fix.replaces?.length && (
          <>
            <dt>Earlier</dt>
            <dd>
              {fix.replaces.map((older) => (
                <div key={older.id}>
                  {older.title} <code>{older.id}</code>
                </div>
              ))}
            </dd>
          </>
        )}
        <dt>Replay</dt>
        <dd>
          {before && after && fix.result ? (
            <a href={runHref(fix.result.id)}>
              {before.pass}/{before.graded} passed before, {after.pass}/{after.graded} after
            </a>
          ) : fix.status !== "open" ? (
            "Not tested"
          ) : (
            <>
              Not tested yet. <code>agent-replay run SUITE --claude opus --fix {fix.id}</code>
            </>
          )}
        </dd>
      </dl>
    </article>
  );
}

export function ReplayFixes() {
  const { data, error, loading, reload } = useAsync(
    (signal) => get<{ fixes: Fix[] }>("/replay/fixes", {}, signal),
    [],
  );
  return (
    <>
      <div className="rp-row rp-toolbar">
        <span>Edits to the instructions that caused a failure. Nothing here changes your files.</span>
        <button disabled={loading} onClick={reload}>
          {loading ? "Loading…" : "Refresh"}
        </button>
      </div>
      {error ? (
        <p role="alert">{error.message}</p>
      ) : data?.fixes.length === 0 ? (
        <section className="rp-empty">
          <h2>No fixes yet</h2>
          <p>
            Sort your sessions on this machine for free with <code>agent-replay suggest</code>. Add an analyst to
            read the few cases that matter.
          </p>
          <code>agent-replay suggest --analyst claude</code>
        </section>
      ) : (
        data?.fixes.map((fix) => <Card key={fix.id} fix={fix} />)
      )}
    </>
  );
}
