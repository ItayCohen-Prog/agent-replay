import { useEffect, useState } from "react";
import { api, type SearchHit } from "../api";
import { useAsync } from "../lib/hooks";
import { navigate, sessionHref, withParams, type Route } from "../lib/router";
import { fmtDate, KIND_LABELS } from "../lib/format";
import { ModelBadge } from "../components/Badges";
import { IconSearch } from "../components/icons";

type Mode = "both" | "semantic" | "text";

function Snippet({ text, marked }: { text: string; marked: boolean }) {
  // Full-text snippets wrap matched terms in [brackets]; show those as highlights.
  if (!marked) return <>{text}</>;
  const parts = text.split(/\[([^[\]\n]{1,80})\]/);
  return (
    <>
      {parts.map((p, i) => (i % 2 === 1 ? <mark key={i}>{p}</mark> : <span key={i}>{p}</span>))}
    </>
  );
}

function HitList({ q, mode }: { q: string; mode: "semantic" | "text" }) {
  const res = useAsync((s) => (q ? api.search(q, mode, 50, s) : Promise.resolve({ mode, items: [] as SearchHit[] })), [q, mode]);
  return (
    <section className="hit-col" aria-label={mode === "semantic" ? "Related by meaning" : "Exact text matches"}>
      <h2>
        {mode === "semantic" ? "Related by meaning" : "Exact text matches"}
        {res.data && <span className="dim"> · {res.data.items.length}</span>}
      </h2>
      {res.loading && <div className="list-empty"><span className="spinner" /></div>}
      {res.error && <div className="list-empty error-text">Search failed: {res.error.message}</div>}
      {res.data && !res.loading && res.data.items.length === 0 && (
        <div className="list-empty">{mode === "semantic" ? "Nothing related found. Embeddings may still be building." : "No exact matches."}</div>
      )}
      {res.data?.items.map((h, i) => (
        <a key={`${h.session_id}-${h.segment_id ?? ""}-${h.message_id ?? ""}-${i}`} className="hit" href={sessionHref(h.session_id, h.message_id != null ? { m: h.message_id } : { seq: h.first_seq })}>
          <div className="hit-head">
            <span className="hit-title">{h.label || h.session_title || "Untitled"}</span>
            {mode === "semantic" && <span className="hit-score" title="Similarity">{(h.score * 100).toFixed(0)}</span>}
          </div>
          {h.label && h.session_title && <div className="hit-session">{h.session_title}</div>}
          <p className="hit-snippet">
            <Snippet text={h.snippet ?? ""} marked={mode === "text"} />
          </p>
          <div className="hit-meta">
            {h.kind && <span className={`kind-dot kd-${h.kind}`}>{KIND_LABELS[h.kind]}</span>}
            <ModelBadge model={h.model} provider={h.provider} />
            <span className="dim">{fmtDate(h.ts)}</span>
          </div>
        </a>
      ))}
    </section>
  );
}

export function SearchView({ route }: { route: Route }) {
  const q = route.params.get("q") ?? "";
  const mode = (route.params.get("mode") as Mode) || "both";
  const [input, setInput] = useState(q);
  useEffect(() => setInput(q), [q]);

  const submit = (nq: string, nm: Mode = mode) => navigate(withParams("search", { q: nq.trim(), mode: nm === "both" ? null : nm }));

  return (
    <div className="search-view">
      <form
        className="search-hero"
        onSubmit={(e) => {
          e.preventDefault();
          submit(input);
        }}
      >
        <label className="search-big">
          <IconSearch size={18} />
          <input spellCheck={false} autoFocus value={input} onChange={(e) => setInput(e.target.value)} placeholder="Search every session, by meaning or exact words" aria-label="Search query" />
        </label>
        <div className="segmented" role="radiogroup" aria-label="Search mode">
          {(["both", "semantic", "text"] as Mode[]).map((m) => (
            <button type="button" key={m} role="radio" aria-checked={mode === m} onClick={() => submit(input, m)}>
              {m === "both" ? "Both" : m === "semantic" ? "Meaning" : "Exact text"}
            </button>
          ))}
        </div>
      </form>
      {!q ? (
        <div className="list-empty">Type a question or phrase. “Meaning” finds related turns even when the words differ; “Exact text” matches words.</div>
      ) : (
        <div className={`hit-cols ${mode === "both" ? "two" : ""}`}>
          {mode !== "text" && <HitList q={q} mode="semantic" />}
          {mode !== "semantic" && <HitList q={q} mode="text" />}
        </div>
      )}
    </div>
  );
}
