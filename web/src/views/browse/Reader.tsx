import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { api, KINDS, type Kind, type Message, type SessionDetail, type SessionSummary } from "../../api";
import { ModelBadge, SourceBadge } from "../../components/Badges";
import { IconBranch, IconChevron, IconFolder, IconMirror, IconSubagent, SourceIcon } from "../../components/icons";
import { useStored } from "../../lib/hooks";
import { sessionHref } from "../../lib/router";
import { css, sourceColor } from "../../lib/colors";
import {
  basename,
  fmtCompact,
  fmtDateTime,
  KIND_SHORT,
  relationLabel,
  sourceLabel,
  titleOf,
} from "../../lib/format";
import { MessageItem } from "./MessageItem";

const PAGE = 200;
const DEFAULT_KINDS: Kind[] = ["user", "agent", "thinking", "output", "tool_call", "tool_result", "event"];

const ESTIMATE: Record<Kind, number> = {
  user: 120,
  agent: 160,
  thinking: 40,
  output: 220,
  tool_call: 32,
  tool_result: 32,
  context: 32,
  event: 34,
};

interface Props {
  sessionId: string;
  detail: SessionDetail | undefined;
  detailError: Error | undefined;
  targetMessage: number | null;
  targetSeq: number | null;
  reveal: string | null;
}

function SessionLink({ s, icon }: { s: SessionSummary; icon?: React.ReactNode }) {
  return (
    <a className="session-link" href={sessionHref(s.id)} title={`${titleOf(s)} · ${sourceLabel(s.source)}`}>
      <span style={{ color: css(sourceColor(s.source)) }}>{icon ?? <SourceIcon source={s.source} size={12} />}</span>
      <span className="session-link-title">{titleOf(s)}</span>
      {s.relation && <em>{relationLabel(s.relation)}</em>}
    </a>
  );
}

export function Reader({ sessionId, detail, detailError, targetMessage, targetSeq, reveal }: Props) {
  const [kinds, setKinds] = useStored<Kind[]>("reader.kinds", DEFAULT_KINDS);
  const [inherited, setInherited] = useStored<boolean>("reader.inherited", false);
  const [thinkingOpen, setThinkingOpen] = useStored<boolean>("reader.thinkingOpen", false);
  const [overrides, setOverrides] = useState<Map<number, boolean>>(new Map());
  const [showAllChildren, setShowAllChildren] = useState(false);

  // A direct evidence link can reveal a filtered kind for this visit only.
  const [dismissed, setDismissed] = useState(false);
  const temporary = !dismissed && KINDS.find((k) => k === reveal && !kinds.includes(k));
  const kindKey = KINDS.filter((k) => kinds.includes(k) || k === temporary).join(",");
  const queryKey = `${sessionId}|${kindKey}|${inherited ? 1 : 0}`;

  const [total, setTotal] = useState<number | null>(null);
  const [pages, setPages] = useState<Map<number, Message[]>>(new Map());
  const [listError, setListError] = useState<string | null>(null);
  const [highlight, setHighlight] = useState<number | null>(null);
  const [retry, setRetry] = useState(0);
  const loadingPages = useRef<Set<number>>(new Set());
  const fetchedPages = useRef<Set<number>>(new Set());
  const keyRef = useRef(queryKey);
  keyRef.current = queryKey;
  const scrollRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const pendingScroll = useRef<number | null>(null);

  const params = useMemo(
    () => ({ kinds: kindKey, inherited: inherited ? 1 : 0 }),
    [kindKey, inherited],
  );

  const ingest = useCallback((key: string, offset: number, items: Message[], tot: number) => {
    if (keyRef.current !== key) return;
    setTotal(tot);
    setPages((prev) => {
      const next = new Map(prev);
      // Split arbitrary offsets (from `around`) into aligned pages where whole.
      for (let i = 0; i < items.length; i++) {
        const idx = offset + i;
        const p = Math.floor(idx / PAGE);
        let arr = next.get(p);
        if (!arr || arr === prev.get(p)) {
          arr = arr ? [...arr] : [];
          next.set(p, arr);
        }
        arr[idx - p * PAGE] = items[i];
      }
      return next;
    });
  }, []);

  const loadPage = useCallback(
    (p: number) => {
      const key = keyRef.current;
      if (loadingPages.current.has(p)) return;
      loadingPages.current.add(p);
      api
        .messages(sessionId, { ...params, offset: p * PAGE, limit: PAGE })
        .then((r) => {
          if (keyRef.current === key) fetchedPages.current.add(p);
          ingest(key, r.offset ?? p * PAGE, r.items, r.total);
        })
        .catch((e: Error) => keyRef.current === key && setListError(e.message))
        .finally(() => {
          if (keyRef.current === key) loadingPages.current.delete(p);
        });
    },
    [sessionId, params, ingest],
  );

  // Reset and load the first page (or the page around a deep-link target).
  useEffect(() => {
    setTotal(null);
    setPages(new Map());
    setListError(null);
    loadingPages.current = new Set();
    fetchedPages.current = new Set();
    setOverrides(new Map());
    setHighlight(null);
    pendingScroll.current = null;
    const key = queryKey;
    const ctl = new AbortController();
    if (!kindKey) {
      setTotal(0);
      return;
    }

    const openAround = async (mid: number, seqTarget: number | null) => {
      const r = await api.messages(sessionId, { ...params, around: mid, limit: PAGE }, ctl.signal);
      ingest(key, r.offset ?? 0, r.items, r.total);
      let i = r.items.findIndex((m) => m.id === mid);
      if (i < 0 && seqTarget != null) i = r.items.findIndex((m) => m.seq >= seqTarget);
      if (i < 0) i = r.items.findIndex((m) => m.id > mid);
      if (i >= 0) {
        pendingScroll.current = (r.offset ?? 0) + i;
        setHighlight(r.items[i].id);
      }
    };

    (async () => {
      try {
        if (targetMessage != null) {
          await openAround(targetMessage, null);
        } else if (targetSeq != null) {
          const r = await api.messages(sessionId, { ...params, around_seq: targetSeq, limit: PAGE }, ctl.signal);
          ingest(key, r.offset ?? 0, r.items, r.total);
          const i = r.items.findIndex((m) =>
            reveal ? m.seq === targetSeq && m.kind === reveal : m.seq >= targetSeq,
          );
          if (i >= 0) {
            if (reveal) setOverrides(new Map([[r.items[i].id, true]]));
            pendingScroll.current = (r.offset ?? 0) + i;
            setHighlight(r.items[i].id);
          }
        } else {
          const r = await api.messages(sessionId, { ...params, offset: 0, limit: PAGE }, ctl.signal);
          ingest(key, 0, r.items, r.total);
        }
      } catch (e) {
        if (!ctl.signal.aborted) setListError((e as Error).message);
      }
    })();
    return () => ctl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queryKey, targetMessage, targetSeq, retry]);

  // The session grew (or changed) while open: re-read the last page, which also brings the
  // new total, so the list extends without losing the reading position. The count only
  // counts as caught up once that read succeeded; a failed read is retried on the next
  // status poll (every refresh hands over a new `detail`).
  const nMessages = detail?.session.id === sessionId ? detail.session.n_messages : undefined;
  const syncedN = useRef<number | undefined>(undefined);
  const tailBusy = useRef(false);
  useEffect(() => {
    if (nMessages == null) return;
    if (syncedN.current == null) {
      syncedN.current = nMessages; // the first page load reads the current state
      return;
    }
    if (syncedN.current === nMessages || total == null || !kindKey || tailBusy.current) return;
    const want = nMessages;
    const key = keyRef.current;
    const p = Math.floor(Math.max(total - 1, 0) / PAGE);
    tailBusy.current = true;
    api
      .messages(sessionId, { ...params, offset: p * PAGE, limit: PAGE })
      .then((r) => {
        if (keyRef.current !== key) return;
        fetchedPages.current.add(p);
        ingest(key, r.offset ?? p * PAGE, r.items, r.total);
        syncedN.current = want;
      })
      .catch(() => {})
      .finally(() => {
        tailBusy.current = false;
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nMessages, detail]);

  const count = total ?? 0;
  const getMsg = (i: number): Message | undefined => pages.get(Math.floor(i / PAGE))?.[i % PAGE];

  const [scrollMargin, setScrollMargin] = useState(0);
  useEffect(() => {
    const el = listRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setScrollMargin(el.offsetTop));
    ro.observe(el.parentElement!);
    setScrollMargin(el.offsetTop);
    return () => ro.disconnect();
  }, [detail]);

  const isExpanded = useCallback(
    (m: Message) => {
      const o = overrides.get(m.id);
      if (o !== undefined) return o;
      return m.kind === "thinking" ? thinkingOpen : false;
    },
    [overrides, thinkingOpen],
  );

  const virt = useVirtualizer({
    count,
    getScrollElement: () => scrollRef.current,
    estimateSize: (i) => {
      const m = getMsg(i);
      if (!m) return 80;
      if (m.kind === "thinking" && isExpanded(m)) return 200;
      return ESTIMATE[m.kind] ?? 80;
    },
    getItemKey: (i) => getMsg(i)?.id ?? `i${i}`,
    overscan: 6,
    scrollMargin,
  });

  const items = virt.getVirtualItems();

  // Load missing pages for the visible range.
  useEffect(() => {
    if (!items.length) return;
    const first = Math.floor(items[0].index / PAGE);
    const last = Math.floor(items[items.length - 1].index / PAGE);
    // A page is loaded when every slot the visible range needs is filled; partial pages
    // (e.g. from an older unaligned response) are fetched again.
    const complete = (p: number) => {
      const arr = pages.get(p);
      if (!arr) return false;
      if (fetchedPages.current.has(p)) return true; // fetched whole once; trust it
      const want = Math.min(PAGE, count - p * PAGE);
      for (let i = 0; i < want; i++) if (arr[i] === undefined) return false;
      return true;
    };
    for (let p = first; p <= last; p++) if (!complete(p)) loadPage(p);
    // Prefetch the next page near the bottom.
    const tail = items[items.length - 1].index;
    if (tail % PAGE > PAGE - 40 && (last + 1) * PAGE < count && !pages.has(last + 1)) loadPage(last + 1);
  }, [items, pages, loadPage, count]);

  // Deep-link scroll once the list knows its size.
  useEffect(() => {
    if (pendingScroll.current == null || !count) return;
    const idx = pendingScroll.current;
    pendingScroll.current = null;
    requestAnimationFrame(() => {
      virt.scrollToIndex(idx, { align: "center" });
      setTimeout(() => virt.scrollToIndex(idx, { align: "center" }), 120);
    });
  }, [count, virt]);

  useEffect(() => {
    if (highlight == null) return;
    const t = setTimeout(() => setHighlight(null), 2600);
    return () => clearTimeout(t);
  }, [highlight]);

  // Scroll to top on session change (without a target).
  useEffect(() => {
    if (targetMessage == null && targetSeq == null) scrollRef.current?.scrollTo({ top: 0 });
  }, [sessionId, targetMessage, targetSeq]);

  const linkTitles = useMemo(() => {
    const m = new Map<string, { title: string; relation: string | null }>();
    for (const c of detail?.children ?? []) m.set(c.id, { title: titleOf(c), relation: c.relation });
    if (detail?.parent) m.set(detail.parent.id, { title: titleOf(detail.parent), relation: null });
    return m;
  }, [detail]);

  const toggleKind = (k: Kind) => {
    if (k === temporary) setDismissed(true);
    else setKinds((prev) => (prev.includes(k) ? prev.filter((x) => x !== k) : [...prev, k]));
  };

  const s = detail?.session;
  const counts = s?.counts ?? {};
  const sessionModel = s?.model ?? null;
  const children = detail?.children ?? [];
  const shownChildren = showAllChildren ? children : children.slice(0, 6);

  if (detailError)
    return (
      <section className="reader reader-empty">
        <div className="empty-card">
          <h2>Session not found</h2>
          <p>{detailError.message}. It may have been removed from the index, or the link is incomplete.</p>
          <a className="pill" href="#/browse">
            Back to browse
          </a>
        </div>
      </section>
    );

  return (
    <section className="reader" aria-label="Transcript">
      <div className="reader-scroll" ref={scrollRef}>
        <header className="reader-head">
          {detail && detail.ancestors.length > 0 && (
            <nav className="crumbs" aria-label="Parent sessions">
              {detail.ancestors.map((a) => (
                <span key={a.id} className="crumb">
                  <a href={sessionHref(a.id)}>{titleOf(a)}</a>
                  <IconChevron size={10} />
                </span>
              ))}
              <span className="crumb crumb-current">{s?.relation ? relationLabel(s.relation) : "this session"}</span>
            </nav>
          )}
          <h1 className="reader-title">{s ? titleOf(s) : <span className="skeleton-line" />}</h1>
          {s && (
            <>
              <div className="reader-meta">
                <SourceBadge source={s.source} harness={s.harness} />
                {(s.models?.length ? s.models : s.model ? [s.model] : []).map((m, i) => (
                  <ModelBadge key={m} model={m} provider={s.providers?.[i] ?? (s.models.length === 1 ? s.provider : null)} />
                ))}
              </div>
              <dl className="reader-facts">
                {s.project && (
                  <div>
                    <dt>
                      <IconFolder size={12} /> Project
                    </dt>
                    <dd title={s.project}>
                      {(s as { project_label?: string }).project_label ?? basename(s.project)}
                      <span className="dim"> {s.project}</span>
                    </dd>
                  </div>
                )}
                {s.git_branch && (
                  <div>
                    <dt>
                      <IconBranch size={12} /> Branch
                    </dt>
                    <dd className="mono">{s.git_branch}</dd>
                  </div>
                )}
                <div>
                  <dt>Started</dt>
                  <dd>{fmtDateTime(s.started_at)}</dd>
                </div>
                <div>
                  <dt>Updated</dt>
                  <dd>{fmtDateTime(s.updated_at)}</dd>
                </div>
                <div>
                  <dt>Messages</dt>
                  <dd>{fmtCompact(s.n_messages)}</dd>
                </div>
              </dl>
              {(detail?.mirror_of || (detail?.mirrors.length ?? 0) > 0) && (
                <div className="reader-related">
                  <span className="related-label">
                    <IconMirror size={12} /> {detail?.mirror_of ? "Mirror of" : "Mirrored by"}
                  </span>
                  {detail?.mirror_of && <SessionLink s={detail.mirror_of} />}
                  {detail?.mirrors.map((m) => <SessionLink key={m.id} s={m} />)}
                </div>
              )}
              {children.length > 0 && (
                <div className="reader-related">
                  <span className="related-label">
                    <IconSubagent size={12} /> {children.length} child session{children.length === 1 ? "" : "s"}
                  </span>
                  <div className="related-list">
                    {shownChildren.map((c) => (
                      <SessionLink key={c.id} s={c} icon={<IconSubagent size={12} />} />
                    ))}
                    {children.length > 6 && (
                      <button className="link-btn" onClick={() => setShowAllChildren((v) => !v)}>
                        {showAllChildren ? "Show fewer" : `Show all ${children.length}`}
                      </button>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </header>

        <div className="reader-toolbar" role="toolbar" aria-label="Message filters">
          <div className="kind-chips">
            {KINDS.map((k) => {
              const on = kinds.includes(k) || k === temporary;
              const n = counts[k] ?? 0;
              return (
                <button
                  key={k}
                  className={`kind-chip kc-${k}`}
                  aria-pressed={on}
                  onClick={() => toggleKind(k)}
                  disabled={n === 0 && !on}
                  title={`${on ? "Hide" : "Show"} ${KIND_SHORT[k].toLowerCase()}`}
                >
                  <i />
                  {KIND_SHORT[k]}
                  <span className="kc-n">{fmtCompact(n)}</span>
                </button>
              );
            })}
          </div>
          <div className="toolbar-toggles">
            <label className="switch">
              <input spellCheck={false} type="checkbox" checked={thinkingOpen} onChange={(e) => {
                setThinkingOpen(e.target.checked);
                setOverrides(new Map());
              }} />
              <span>Expand thinking</span>
            </label>
            <label className="switch">
              <input spellCheck={false} type="checkbox" checked={inherited} onChange={(e) => setInherited(e.target.checked)} />
              <span title="History copied from the parent session">Inherited history</span>
            </label>
          </div>
        </div>

        <div className="msg-list" ref={listRef} style={{ height: virt.getTotalSize() } as CSSProperties}>
          {items.map((vi) => {
            const m = getMsg(vi.index);
            return (
              <div
                key={vi.key}
                data-index={vi.index}
                ref={virt.measureElement}
                className={`msg-slot slot-${m?.kind ?? "pending"}`}
                style={{ transform: `translateY(${vi.start - scrollMargin}px)` }}
              >
                {m ? (
                  <MessageItem
                    m={m}
                    sessionModel={sessionModel}
                    highlighted={m.id === highlight}
                    linkTitles={linkTitles}
                    ui={{
                      expanded: isExpanded(m),
                      toggle: () => setOverrides((o) => new Map(o).set(m.id, !isExpanded(m))),
                    }}
                  />
                ) : (
                  <div className="msg-placeholder" />
                )}
              </div>
            );
          })}
        </div>
        {total === 0 && !listError && (
          <div className="list-empty">
            {kindKey ? "No messages of the selected kinds in this session." : "Every message kind is hidden. Turn one on above."}
          </div>
        )}
        {listError && (
          <div className="list-empty error-text">
            Could not load messages: {listError}{" "}
            <button className="link-btn" onClick={() => setRetry((n) => n + 1)}>
              Retry
            </button>
          </div>
        )}
        {total != null && total > 0 && <div className="list-end">End of transcript · {fmtCompact(total)} messages shown</div>}
      </div>
    </section>
  );
}
