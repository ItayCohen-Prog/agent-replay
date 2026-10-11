import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { api, KINDS, type Kind, type Message } from "../api";
import { useAsync, useDebounced } from "../lib/hooks";
import { navigate, sessionHref, withParams, type Route } from "../lib/router";
import { css, KIND_COLORS, modelColor, providerColor } from "../lib/colors";
import { fmtCompact, fmtDateTime, fmtNum, KIND_LABELS, providerLabel, sourceLabel } from "../lib/format";
import { ModelBadge } from "../components/Badges";
import { IconSearch, SourceIcon } from "../components/icons";

const AUTHOR_KINDS = [
  { id: "", label: "Anyone" },
  { id: "human", label: "Human" },
  { id: "model", label: "Model" },
  { id: "program", label: "Program" },
  { id: "tool", label: "Tool" },
  { id: "system", label: "System" },
];

const DEFAULT_FEED_KINDS: Kind[] = ["user", "agent", "output"];

interface Facet {
  id: string;
  label?: string;
  provider?: string | null;
  count: number;
}

function FeedCard({ m }: { m: Message }) {
  const [open, setOpen] = useState(false);
  const [full, setFull] = useState<{ text: string; complete: boolean } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const text = full?.text ?? m.text;
  const cut = m.truncated && !full?.complete;
  const long = text.length > 600 || m.truncated;
  const loadFull = () => {
    setLoading(true);
    setError(null);
    api
      .fullText(m.id)
      .then((r) => setFull({ text: r.text, complete: r.complete }))
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  };
  return (
    <article className={`feed-card fk-${m.kind}`} style={{ "--kind": KIND_COLORS[m.kind] } as CSSProperties}>
      <header className="feed-head">
        <span className="feed-kind">
          {m.kind === "output" && m.final ? "Final answer" : m.kind === "output" && m.tool === "commentary" ? "Commentary" : KIND_LABELS[m.kind]}
          {m.kind === "agent" && m.direction && <em> · {m.direction === "out" ? "sent" : m.direction === "reply" ? "result" : "received"}</em>}
        </span>
        {m.kind === "agent" && (m.author || m.recipient) && (
          <span className="feed-route">
            {m.direction === "reply" || m.direction === "in" ? `${m.author ?? "?"} → ${m.recipient ?? "this agent"}` : `→ ${m.recipient ?? "agent"}`}
          </span>
        )}
        {m.tool && m.kind !== "output" && <span className="tag tag-mono">{m.tool}</span>}
        <ModelBadge model={m.model} provider={m.provider} />
        <time>{fmtDateTime(m.ts)}</time>
      </header>
      <div className={`feed-text ${long && !open ? "clamped" : ""}`}>{text}</div>
      {open && cut && (
        <div className="truncated">
          <span>
            Showing {fmtNum(text.length)} of {fmtNum(m.text_len)} characters
            {full ? "; the rest could not be recovered from the archive" : ""}
          </span>
          {!full && (
            <button className="link-btn" onClick={loadFull} disabled={loading}>
              {loading ? "Loading…" : "Load the full text"}
            </button>
          )}
          {error && <span className="error-text">Could not load the full text: {error}</span>}
        </div>
      )}
      <footer className="feed-foot">
        <a href={sessionHref(m.session_id, { m: m.id })} className="feed-session">
          <SourceIcon source={m.session_source} size={12} />
          <span>{m.session_title || "Untitled session"}</span>
        </a>
        <span className="dim">{sourceLabel(m.session_source)}</span>
        {long && (
          <button className="link-btn" onClick={() => setOpen((o) => !o)}>
            {open ? "Show less" : "Show more"}
          </button>
        )}
      </footer>
    </article>
  );
}

export function MessagesView({ route }: { route: Route }) {
  const p = route.params;
  const provider = p.get("provider") ?? "";
  const model = p.get("model") ?? "";
  const source = p.get("source") ?? "";
  const author = p.get("author") ?? "";
  const kindParam = p.get("kind");
  const kinds: Kind[] = kindParam === null ? DEFAULT_FEED_KINDS : (kindParam.split(",").filter((k) => KINDS.includes(k as Kind)) as Kind[]);
  const qParam = p.get("q") ?? "";
  const [q, setQ] = useState(qParam);
  const dq = useDebounced(q.trim(), 350);

  const set = (patch: Record<string, string | null>) => {
    const next: Record<string, string | null> = {
      provider,
      model,
      source,
      author,
      kind: kindParam === null ? null : kinds.join(","),
      q: qParam,
      ...patch,
    };
    if (next.kind === null) delete next.kind;
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(next)) if (v !== null && v !== undefined && (v !== "" || k === "kind")) sp.set(k, v);
    const s = sp.toString();
    navigate(`#/messages${s ? `?${s}` : ""}`, true);
  };

  useEffect(() => {
    if (dq !== qParam) set({ q: dq });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dq]);

  const facets = useAsync((s) => api.facets(s), []);
  const raw = facets.data as (typeof facets.data & { message_models?: Facet[] }) | undefined;
  const models: Facet[] = raw?.message_models ?? raw?.models ?? [];
  const providers = useMemo(() => {
    // Message-level provider counts, summed from per-model message counts when available.
    if (raw?.message_models) {
      const m = new Map<string, number>();
      for (const f of raw.message_models) m.set(f.provider ?? "unknown", (m.get(f.provider ?? "unknown") ?? 0) + f.count);
      return [...m.entries()].map(([id, count]) => ({ id, count })).sort((a, b) => b.count - a.count);
    }
    return raw?.providers ?? [];
  }, [raw]);
  const shownModels = provider ? models.filter((m) => m.provider === provider) : models;

  const filterKey = JSON.stringify([provider, model, source, author, kinds.join(","), qParam]);
  const [items, setItems] = useState<Message[]>([]);
  const [next, setNext] = useState<{ ts: number; id: number } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const keyRef = useRef(filterKey);
  keyRef.current = filterKey;
  const sentinel = useRef<HTMLDivElement>(null);

  const load = (before: { ts: number; id: number } | null) => {
    const key = filterKey;
    setLoading(true);
    setError(null);
    api
      .feed({
        provider,
        model,
        source,
        author_kind: author,
        kind: kinds.join(","),
        q: qParam,
        before: before?.ts,
        before_id: before?.id,
        limit: 60,
      })
      .then((r) => {
        if (keyRef.current !== key) return;
        setItems((prev) => {
          if (before == null) return r.items;
          const seen = new Set(prev.map((m) => m.id));
          return [...prev, ...r.items.filter((m) => !seen.has(m.id))];
        });
        setNext(r.next_before != null && r.next_before_id != null ? { ts: r.next_before, id: r.next_before_id } : null);
        setDone(r.next_before == null);
      })
      .catch((e: Error) => keyRef.current === key && setError(e.message))
      .finally(() => keyRef.current === key && setLoading(false));
  };

  useEffect(() => {
    setItems([]);
    setNext(null);
    setDone(false);
    if (kinds.length === 0) {
      setDone(true);
      return;
    }
    load(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filterKey]);

  useEffect(() => {
    const el = sentinel.current;
    if (!el) return;
    const io = new IntersectionObserver((entries) => {
      if (entries[0].isIntersecting && !loading && !done && next != null) load(next);
    }, { rootMargin: "600px" });
    io.observe(el);
    return () => io.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loading, done, next, filterKey]);

  const toggleKind = (k: Kind) => {
    const n = kinds.includes(k) ? kinds.filter((x) => x !== k) : [...kinds, k];
    set({ kind: KINDS.filter((x) => n.includes(x)).join(",") });
  };

  return (
    <div className="messages-view">
      <aside className="filters" aria-label="Message filters">
        <label className="field-search">
          <IconSearch size={13} />
          <input spellCheck={false} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Full-text search" aria-label="Full-text search" />
        </label>

        <section className="filter-group">
          <h3>Kind</h3>
          <div className="kind-chips vertical">
            {KINDS.map((k) => (
              <button key={k} className={`kind-chip kc-${k}`} aria-pressed={kinds.includes(k)} onClick={() => toggleKind(k)}>
                <i />
                {KIND_LABELS[k]}
                <span className="kc-n">{fmtCompact(raw?.kinds.find((f) => f.id === k)?.count)}</span>
              </button>
            ))}
          </div>
        </section>

        <section className="filter-group">
          <h3>Provider</h3>
          <ul className="facet-list">
            <li>
              <button aria-pressed={!provider} onClick={() => set({ provider: "", model: "" })}>
                <span>All providers</span>
              </button>
            </li>
            {providers.map((f) => (
              <li key={f.id}>
                <button aria-pressed={provider === f.id} onClick={() => set({ provider: provider === f.id ? "" : f.id, model: "" })}>
                  <i className="facet-dot" style={{ background: css(providerColor(f.id === "unknown" ? null : f.id)) }} />
                  <span>{providerLabel(f.id)}</span>
                  <span className="facet-n">{fmtCompact(f.count)}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>

        <section className="filter-group">
          <h3>Model</h3>
          <ul className="facet-list">
            {shownModels.map((f) => (
              <li key={f.id}>
                <button aria-pressed={model === f.id} onClick={() => set({ model: model === f.id ? "" : f.id })}>
                  <i className="facet-dot" style={{ background: css(f.provider ? providerColor(f.provider) : modelColor(f.id)) }} />
                  <span className="mono-sm">{f.id}</span>
                  <span className="facet-n">{fmtCompact(f.count)}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>

        <section className="filter-group">
          <h3>Source</h3>
          <select value={source} onChange={(e) => set({ source: e.target.value })} aria-label="Source">
            <option value="">All sources</option>
            {raw?.sources.map((f) => (
              <option key={f.id} value={f.id}>
                {f.label ?? sourceLabel(f.id)} ({fmtCompact(f.count)})
              </option>
            ))}
          </select>
        </section>

        <section className="filter-group">
          <h3>Written by</h3>
          <div className="segmented wrap" role="radiogroup" aria-label="Author kind">
            {AUTHOR_KINDS.map((a) => (
              <button key={a.id} role="radio" aria-checked={author === a.id} onClick={() => set({ author: a.id })}>
                {a.label}
              </button>
            ))}
          </div>
        </section>
      </aside>

      <section className="feed" aria-label="Messages">
        <header className="feed-title">
          <h1>
            {model ? <span className="mono">{model}</span> : provider ? providerLabel(provider) : "All models"}
            <span className="dim"> · {kinds.length === KINDS.length ? "every kind" : kinds.map((k) => KIND_LABELS[k].toLowerCase()).join(", ") || "no kinds"}</span>
          </h1>
          <p className="dim">Newest first{qParam ? ` · matching “${qParam}”` : ""}</p>
        </header>
        {items.map((m) => (
          <FeedCard key={m.id} m={m} />
        ))}
        {error && (
          <div className="list-empty error-text">
            Could not load messages: {error}{" "}
            <button className="link-btn" onClick={() => load(next)}>
              Retry
            </button>
          </div>
        )}
        {!loading && !error && items.length === 0 && (
          <div className="list-empty">
            {kinds.length === 0 ? "Pick at least one message kind on the left." : "No messages match these filters."}{" "}
            {(provider || model || source || author || qParam) && (
              <a href={withParams("messages", {})}>Clear filters</a>
            )}
          </div>
        )}
        <div ref={sentinel} className="feed-sentinel">
          {loading && <span className="spinner" />}
          {done && items.length > 0 && <span className="dim">No older messages</span>}
        </div>
      </section>
    </div>
  );
}
