import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type GroupBy, type SessionDetail, type SessionSummary, type TreeGroup } from "../../api";
import { useDebounced, useStored } from "../../lib/hooks";
import { navigate, sessionHref } from "../../lib/router";
import { fmtCompact, fmtDate, providerLabel, relationLabel, sourceLabel, titleOf } from "../../lib/format";
import { IconChevron, IconSearch, IconSubagent, SourceIcon } from "../../components/icons";
import { css, providerColor, sourceColor } from "../../lib/colors";

const GROUPS: { id: GroupBy; label: string }[] = [
  { id: "project", label: "Project" },
  { id: "source", label: "Source" },
  { id: "provider", label: "Provider" },
  { id: "model", label: "Model" },
  { id: "date", label: "Date" },
];

const PAGE = 100;

interface ChildState {
  items: SessionSummary[];
  total: number;
  loading: boolean;
  error?: string;
}

type Row =
  | { type: "group"; key: string; group: TreeGroup; depth: 0 }
  | { type: "session"; key: string; s: SessionSummary; depth: number; parentKey: string }
  | { type: "more"; key: string; parentKey: string; depth: number; remaining: number }
  | { type: "status"; key: string; depth: number; text: string };

function groupKeyFor(by: GroupBy, s: SessionSummary & { project_key?: string }): string | null {
  switch (by) {
    case "project":
      return s.project_key ?? s.project;
    case "source":
      return s.source;
    case "provider":
      return s.provider || "unknown";
    case "model":
      return s.model || "unknown";
    case "date": {
      const t = s.started_at ?? s.updated_at;
      if (!t) return null;
      const d = new Date(t * 1000);
      return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    }
  }
}

function groupLabel(by: GroupBy, g: TreeGroup): string {
  if (by === "source") return g.label || sourceLabel(g.key);
  if (by === "provider") return g.label || providerLabel(g.key);
  if (by === "date") {
    const [y, m] = g.key.split("-").map(Number);
    if (y && m) return new Date(y, m - 1, 1).toLocaleDateString(undefined, { year: "numeric", month: "long" });
  }
  return g.label || g.key || "(none)";
}

export function Tree({ selectedId, detail }: { selectedId: string | null; detail: SessionDetail | undefined }) {
  const [by, setBy] = useStored<GroupBy>("tree.by", "project");
  const [groups, setGroups] = useState<TreeGroup[] | null>(null);
  const [groupsError, setGroupsError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [children, setChildren] = useState<Map<string, ChildState>>(new Map());
  const [filter, setFilter] = useState("");
  const dFilter = useDebounced(filter.trim(), 220);
  const [filtered, setFiltered] = useState<ChildState | null>(null);
  const [focusKey, setFocusKey] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const childrenRef = useRef(children);
  childrenRef.current = children;
  const autoExpandedFor = useRef<string | null>(null);

  // Top-level groups
  useEffect(() => {
    const ctl = new AbortController();
    setGroups(null);
    setGroupsError(null);
    setExpanded(new Set());
    setChildren(new Map());
    autoExpandedFor.current = null;
    api
      .tree(by, ctl.signal)
      .then((r) => setGroups(r.groups))
      .catch((e: Error) => !ctl.signal.aborted && setGroupsError(e.message));
    return () => ctl.abort();
  }, [by]);

  const load = useCallback(
    (nodeKey: string, append = false) => {
      const prev = childrenRef.current.get(nodeKey);
      if (prev?.loading) return;
      const offset = append && prev ? prev.items.length : 0;
      const params: Record<string, string | number | boolean> = { limit: PAGE, offset, sort: "updated" };
      if (nodeKey.startsWith("g:")) {
        params.by = by;
        params.key = nodeKey.slice(2);
        params.roots = true;
      } else {
        params.parent = nodeKey.slice(2);
        params.sort = "started";
      }
      setChildren((m) => new Map(m).set(nodeKey, { items: prev?.items ?? [], total: prev?.total ?? 0, loading: true }));
      api
        .sessions(params)
        .then((r) =>
          setChildren((m) =>
            new Map(m).set(nodeKey, {
              items: append && prev ? [...prev.items, ...r.items] : r.items,
              total: r.total,
              loading: false,
            }),
          ),
        )
        .catch((e: Error) =>
          setChildren((m) => new Map(m).set(nodeKey, { items: prev?.items ?? [], total: 0, loading: false, error: e.message })),
        );
    },
    [by],
  );

  const toggle = useCallback(
    (nodeKey: string, open?: boolean) => {
      setExpanded((s) => {
        const n = new Set(s);
        const willOpen = open ?? !n.has(nodeKey);
        if (willOpen) {
          n.add(nodeKey);
          if (!childrenRef.current.has(nodeKey)) load(nodeKey);
        } else n.delete(nodeKey);
        return n;
      });
    },
    [load],
  );

  // Reveal the open session: expand its group and ancestor chain.
  useEffect(() => {
    if (!detail || !groups || autoExpandedFor.current === detail.session.id) return;
    autoExpandedFor.current = detail.session.id;
    const chain = [...detail.ancestors];
    const root = chain[0] ? { ...chain[0], project_key: by === "project" && chain[0].project === detail.session.project ? (detail.session as { project_key?: string }).project_key : undefined } : detail.session;
    const gk = groupKeyFor(by, root);
    const keys: string[] = [];
    if (gk != null && groups.some((g) => g.key === gk)) keys.push(`g:${gk}`);
    for (const a of chain) keys.push(`s:${a.id}`);
    keys.forEach((k) => toggle(k, true));
    setFocusKey(`s:${detail.session.id}`);
  }, [detail, groups, by, toggle]);

  // Filtered flat list
  useEffect(() => {
    if (!dFilter) {
      setFiltered(null);
      return;
    }
    const ctl = new AbortController();
    setFiltered((f) => ({ items: f?.items ?? [], total: f?.total ?? 0, loading: true }));
    api
      .sessions({ q: dFilter, limit: 200, sort: "updated" }, ctl.signal)
      .then((r) => setFiltered({ items: r.items, total: r.total, loading: false }))
      .catch((e: Error) => !ctl.signal.aborted && setFiltered({ items: [], total: 0, loading: false, error: e.message }));
    return () => ctl.abort();
  }, [dFilter]);

  const rows = useMemo<Row[]>(() => {
    const out: Row[] = [];
    if (filtered) {
      filtered.items.forEach((s) => out.push({ type: "session", key: `f:${s.id}`, s, depth: 0, parentKey: "" }));
      if (!filtered.loading && filtered.items.length === 0)
        out.push({ type: "status", key: "f-empty", depth: 0, text: "No sessions match this filter." });
      return out;
    }
    const addSessions = (parentKey: string, depth: number) => {
      const st = children.get(parentKey);
      if (!st) return;
      for (const s of st.items) {
        const k = `s:${s.id}`;
        out.push({ type: "session", key: k, s, depth, parentKey });
        if (expanded.has(k)) addSessions(k, depth + 1);
      }
      if (st.loading) out.push({ type: "status", key: `${parentKey}-loading`, depth, text: "Loading…" });
      else if (st.error) out.push({ type: "status", key: `${parentKey}-err`, depth, text: `Could not load: ${st.error}` });
      else if (st.items.length < st.total)
        out.push({ type: "more", key: `${parentKey}-more`, parentKey, depth, remaining: st.total - st.items.length });
    };
    for (const g of groups ?? []) {
      const k = `g:${g.key}`;
      out.push({ type: "group", key: k, group: g, depth: 0 });
      if (expanded.has(k)) addSessions(k, 1);
    }
    return out;
  }, [groups, children, expanded, filtered]);

  // Keep focus on an existing row
  const focusIdx = Math.max(
    0,
    rows.findIndex((r) => r.key === focusKey),
  );

  useEffect(() => {
    const el = listRef.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(rows[focusIdx]?.key ?? "")}"]`);
    if (el && listRef.current?.contains(document.activeElement)) el.focus({ preventScroll: false });
    else el?.scrollIntoView({ block: "nearest" });
  }, [focusIdx, rows]);

  const activate = (r: Row) => {
    if (r.type === "group") toggle(r.key);
    else if (r.type === "session") navigate(sessionHref(r.s.id));
    else if (r.type === "more") load(r.parentKey, true);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    const r = rows[focusIdx];
    if (!r) return;
    const move = (d: number) => {
      const n = Math.min(rows.length - 1, Math.max(0, focusIdx + d));
      setFocusKey(rows[n].key);
    };
    switch (e.key) {
      case "ArrowDown":
        e.preventDefault();
        move(1);
        break;
      case "ArrowUp":
        e.preventDefault();
        move(-1);
        break;
      case "Home":
        e.preventDefault();
        setFocusKey(rows[0].key);
        break;
      case "End":
        e.preventDefault();
        setFocusKey(rows[rows.length - 1].key);
        break;
      case "ArrowRight": {
        e.preventDefault();
        const expandable = r.type === "group" || (r.type === "session" && r.s.n_children > 0 && !filtered);
        if (expandable && !expanded.has(r.key)) toggle(r.key, true);
        else if (expandable) move(1);
        break;
      }
      case "ArrowLeft": {
        e.preventDefault();
        if ((r.type === "group" || r.type === "session") && expanded.has(r.key)) toggle(r.key, false);
        else if (r.type === "session" || r.type === "more") {
          if (r.parentKey) setFocusKey(r.parentKey);
        }
        break;
      }
      case "Enter":
      case " ":
        e.preventDefault();
        activate(r);
        break;
    }
  };

  return (
    <aside className="tree-pane" aria-label="Sessions">
      <div className="tree-controls">
        <div className="segmented" role="radiogroup" aria-label="Group by">
          {GROUPS.map((g) => (
            <button key={g.id} role="radio" aria-checked={by === g.id} onClick={() => setBy(g.id)}>
              {g.label}
            </button>
          ))}
        </div>
        <label className="tree-filter">
          <IconSearch size={13} />
          <input spellCheck={false}
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Filter sessions by title or text"
            aria-label="Filter sessions"
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") {
                e.preventDefault();
                const first = rows[0];
                if (first) {
                  setFocusKey(first.key);
                  listRef.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(first.key)}"]`)?.focus();
                }
              } else if (e.key === "Escape") setFilter("");
            }}
          />
          {filtered?.loading && <span className="spinner" />}
        </label>
        {filtered && !filtered.loading && (
          <div className="tree-filter-count">
            {filtered.total > filtered.items.length
              ? `Showing ${filtered.items.length} of ${fmtCompact(filtered.total)} matches`
              : `${filtered.total} match${filtered.total === 1 ? "" : "es"}`}
          </div>
        )}
      </div>
      <div className="tree" role="tree" ref={listRef} onKeyDown={onKeyDown} aria-label="Session tree">
        {groupsError && <div className="tree-status">Could not load groups: {groupsError}</div>}
        {!groups && !groupsError && <div className="tree-status">Loading…</div>}
        {groups && groups.length === 0 && !filtered && <div className="tree-status">No sessions indexed yet.</div>}
        {rows.map((r, i) => {
          const tabIndex = i === focusIdx ? 0 : -1;
          if (r.type === "group") {
            const open = expanded.has(r.key);
            const dotColor =
              by === "source" ? sourceColor(r.group.key) : by === "provider" ? providerColor(r.group.key) : null;
            return (
              <div
                key={r.key}
                data-key={r.key}
                role="treeitem"
                aria-expanded={open}
                aria-level={1}
                tabIndex={tabIndex}
                className="tree-row tree-group"
                onClick={() => {
                  setFocusKey(r.key);
                  toggle(r.key);
                }}
                title={r.group.key}
              >
                <IconChevron size={12} className={`chev ${open ? "open" : ""}`} />
                {by === "source" ? (
                  <span style={{ color: dotColor ? css(dotColor) : undefined }}>
                    <SourceIcon source={r.group.key} size={13} />
                  </span>
                ) : dotColor ? (
                  <i className="tree-dot" style={{ background: css(dotColor) }} />
                ) : null}
                <span className="tree-label">{groupLabel(by, r.group)}</span>
                <span className="tree-count">{fmtCompact(r.group.count)}</span>
              </div>
            );
          }
          if (r.type === "session") {
            // The open session's details are re-read as it grows; show those, not the counts
            // from when its group was loaded.
            const s = detail && detail.session.id === r.s.id ? { ...r.s, ...detail.session } : r.s;
            const open = expanded.has(r.key);
            const hasKids = s.n_children > 0 && !filtered;
            return (
              <div
                key={r.key}
                data-key={r.key}
                role="treeitem"
                aria-level={r.depth + 1}
                aria-expanded={hasKids ? open : undefined}
                aria-selected={s.id === selectedId}
                tabIndex={tabIndex}
                className={`tree-row tree-session ${s.id === selectedId ? "selected" : ""}`}
                style={{ paddingLeft: 10 + r.depth * 14 }}
                onClick={() => {
                  setFocusKey(r.key);
                  navigate(sessionHref(s.id));
                }}
                title={`${titleOf(s)}\n${sourceLabel(s.source)} · ${s.model ?? ""} · ${fmtDate(s.updated_at)}`}
              >
                {hasKids ? (
                  <button
                    className="chev-btn"
                    tabIndex={-1}
                    aria-label={open ? "Collapse" : "Expand"}
                    onClick={(e) => {
                      e.stopPropagation();
                      toggle(r.key);
                    }}
                  >
                    <IconChevron size={12} className={`chev ${open ? "open" : ""}`} />
                  </button>
                ) : (
                  <span className="chev-spacer" />
                )}
                <span className="tree-src" style={{ color: css(sourceColor(s.source)) }}>
                  {s.parent_id ? <IconSubagent size={13} /> : <SourceIcon source={s.source} size={13} />}
                </span>
                <span className="tree-label">
                  {titleOf(s)}
                  {s.relation && <em className="tree-rel"> {relationLabel(s.relation)}</em>}
                </span>
                <span className="tree-meta">
                  {hasKids && <span className="tree-kids">+{s.n_children}</span>}
                  {fmtCompact(s.n_messages)}
                </span>
              </div>
            );
          }
          if (r.type === "more")
            return (
              <div
                key={r.key}
                data-key={r.key}
                role="treeitem"
                tabIndex={tabIndex}
                className="tree-row tree-more"
                style={{ paddingLeft: 30 + r.depth * 14 }}
                onClick={() => load(r.parentKey, true)}
              >
                Show {Math.min(PAGE, r.remaining)} more of {fmtCompact(r.remaining)}
              </div>
            );
          return (
            <div key={r.key} className="tree-status" style={{ paddingLeft: 30 + r.depth * 14 }}>
              {r.text}
            </div>
          );
        })}
      </div>
    </aside>
  );
}
