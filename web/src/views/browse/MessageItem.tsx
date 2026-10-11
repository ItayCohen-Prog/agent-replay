import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, type Message } from "../../api";
import { ModelBadge } from "../../components/Badges";
import { IconChevron, IconLink, IconReturn, IconTool } from "../../components/icons";
import { firstLine, fmtNum, fmtTime, relationLabel } from "../../lib/format";
import { highlightText, highlightWithin, MARKDOWN_LIMIT, renderMarkdown } from "../../lib/markdown";
import { sessionHref } from "../../lib/router";

// Full texts fetched on demand, shared across remounts of virtualised rows.
const fullTexts = new Map<number, { text: string; complete: boolean }>();

export interface MessageUi {
  expanded: boolean;
  toggle: () => void;
}

interface Props {
  m: Message;
  sessionModel: string | null;
  ui: MessageUi;
  highlighted: boolean;
  linkTitles: Map<string, { title: string; relation: string | null }>;
}

function Markdown({ id, text }: { id: string; text: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const big = text.length > MARKDOWN_LIMIT;
  const html = big ? "" : renderMarkdown(id, text);
  useLayoutEffect(() => {
    if (!big) highlightWithin(ref.current);
  }, [html, big]);
  if (big) return <pre className="plain-pre">{text}</pre>;
  return <div ref={ref} className="md" dangerouslySetInnerHTML={{ __html: html }} />;
}

/** Only structured payloads get colour; prose in tool output stays plain. */
function detectLang(text: string): string | undefined {
  const t = text.trimStart();
  if (t.startsWith("{") || t.startsWith("[{") || t.startsWith('["')) return "json";
  if (t.startsWith("diff --git") || t.startsWith("--- a/") || t.startsWith("@@ ")) return "diff";
  return undefined;
}

function CodeBlock({ text }: { text: string }) {
  const [html, setHtml] = useState<string | null>(null);
  const lang = detectLang(text);
  useEffect(() => {
    if (!lang || text.length > 30_000) return;
    let live = true;
    highlightText(text, lang).then((h) => live && setHtml(h));
    return () => {
      live = false;
    };
  }, [text, lang]);
  return (
    <pre className="tool-pre">{html ? <code className="hljs" dangerouslySetInnerHTML={{ __html: html }} /> : <code>{text}</code>}</pre>
  );
}

function useText(m: Message) {
  const [full, setFull] = useState(() => fullTexts.get(m.id) ?? null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const loadFull = () => {
    setLoading(true);
    setError(null);
    api
      .fullText(m.id)
      .then((r) => {
        const got = { text: r.text, complete: r.complete };
        fullTexts.set(m.id, got);
        setFull(got);
      })
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  };
  return { text: full?.text ?? m.text, isFull: full != null, complete: full?.complete ?? false, loading, error, loadFull };
}

function Truncation({ m, t }: { m: Message; t: ReturnType<typeof useText> }) {
  if (!m.truncated || (t.isFull && t.complete)) return null;
  if (t.isFull) {
    return (
      <div className="truncated">
        <span>
          Only {fmtNum(t.text.length)} of {fmtNum(m.text_len)} characters could be recovered from the archive
        </span>
      </div>
    );
  }
  return (
    <div className="truncated">
      <span>
        Showing {fmtNum(m.text.length)} of {fmtNum(m.text_len)} characters
      </span>
      <button className="link-btn" onClick={t.loadFull} disabled={t.loading}>
        {t.loading ? "Loading…" : "Show full"}
      </button>
      {t.error && <span className="error-text">Could not load the full text: {t.error}</span>}
    </div>
  );
}

function Actions({ m }: { m: Message }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    const url = `${location.origin}${location.pathname}${sessionHref(m.session_id, { m: m.id })}`;
    navigator.clipboard?.writeText(url).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    });
  };
  return (
    <span className="msg-actions">
      <time dateTime={m.ts ? new Date(m.ts * 1000).toISOString() : undefined}>{fmtTime(m.ts)}</time>
      <button className="icon-btn" onClick={copy} aria-label="Copy link to this message" title="Copy link to this message">
        {copied ? <span className="copied">Copied</span> : <IconLink size={13} />}
      </button>
    </span>
  );
}

const PREVIEW_KEYS = ["command", "cmd", "file_path", "path", "pattern", "query", "url", "description", "prompt", "message", "task", "title", "name"];

/** One-line summary of a tool call: the most telling argument of its JSON input. */
function toolPreview(text: string): string {
  const t = text.trimStart();
  if (t.startsWith("{") && t.length < 20_000) {
    try {
      const obj = JSON.parse(t) as Record<string, unknown>;
      for (const k of PREVIEW_KEYS) {
        const v = obj[k];
        if (typeof v === "string" && v.trim()) return firstLine(v, 200);
        if (Array.isArray(v) && typeof v[0] === "string") return firstLine(v.join(" "), 200);
      }
      const firstStr = Object.values(obj).find((v) => typeof v === "string" && v.trim()) as string | undefined;
      if (firstStr) return firstLine(firstStr, 200);
    } catch {
      /* not JSON */
    }
  }
  return firstLine(text, 200);
}

function agentHeader(m: Message, sessionModel: string | null, linked?: { title: string; relation: string | null }) {
  const rel = linked?.relation ? ` ${relationLabel(linked.relation)}` : "";
  if (m.direction === "out") {
    const from = m.author ?? m.model ?? sessionModel ?? "this agent";
    const to = m.recipient ? `${m.recipient}${rel}` : (linked?.title ?? "another agent");
    return { label: `${from} → ${to}`, tag: "Sent" };
  }
  if (m.direction === "reply") {
    const from = m.author ?? linked?.title ?? "sub-agent";
    const model = m.model && m.model !== from ? ` (${m.model})` : "";
    return { label: `← result from ${from}${rel}${model}`, tag: "Result" };
  }
  const to = m.recipient ?? sessionModel ?? "this agent";
  const from = m.author ?? (m.author_kind === "program" ? "program" : "parent agent");
  return {
    label: `${to} ← ${from}`,
    tag: m.author_kind === "program" ? "From program" : "Received",
  };
}

export const MessageItem = memo(function MessageItem({ m, sessionModel, ui, highlighted, linkTitles }: Props) {
  const t = useText(m);
  const cls = `msg msg-${m.kind}${highlighted ? " msg-target" : ""}${m.inherited ? " msg-inherited" : ""}`;
  const showModel = m.model && (m.kind === "output" || m.kind === "thinking" || m.kind === "agent" || m.model !== sessionModel);

  switch (m.kind) {
    case "user":
      return (
        <article className={cls} data-mid={m.id}>
          <header className="msg-head">
            <span className="who who-user">You</span>
            {m.inherited && <span className="tag">inherited</span>}
            <Actions m={m} />
          </header>
          <div className="msg-body">
            <Markdown id={`${m.id}:${t.isFull}`} text={t.text} />
            <Truncation m={m} t={t} />
          </div>
        </article>
      );

    case "agent": {
      const linked = m.link_session ? linkTitles.get(m.link_session) : undefined;
      const h = agentHeader(m, sessionModel, linked);
      const long = t.text.length > 1800;
      return (
        <article className={`${cls} dir-${m.direction ?? "in"}`} data-mid={m.id}>
          <header className="msg-head">
            <span className="who who-agent">{h.label}</span>
            <span className="tag">{h.tag}</span>
            {m.tool && <span className="tag tag-mono">{m.tool}</span>}
            {showModel && m.model !== m.author && <ModelBadge model={m.model} provider={m.provider} />}
            {m.link_session && (
              <a className="link-chip" href={sessionHref(m.link_session)} title="Open the linked session">
                Open session ↗
              </a>
            )}
            <Actions m={m} />
          </header>
          <div className={`msg-body ${long && !ui.expanded ? "clamped" : ""}`}>
            <Markdown id={`${m.id}:${t.isFull}`} text={t.text} />
          </div>
          {long && (
            <button className="link-btn clamp-toggle" onClick={ui.toggle}>
              {ui.expanded ? "Show less" : "Show all"}
            </button>
          )}
          <Truncation m={m} t={t} />
        </article>
      );
    }

    case "thinking":
      return (
        <article className={cls} data-mid={m.id}>
          <button className="think-head" onClick={ui.toggle} aria-expanded={ui.expanded}>
            <IconChevron size={12} className={`chev ${ui.expanded ? "open" : ""}`} />
            <span className="who who-thinking">Thinking</span>
            {!ui.expanded && <span className="think-preview">{firstLine(t.text, 140)}</span>}
            <span className="think-len">{fmtNum(m.text_len || t.text.length)} chars</span>
          </button>
          {ui.expanded && (
            <div className="msg-body">
              <Markdown id={`${m.id}:${t.isFull}`} text={t.text} />
              <Truncation m={m} t={t} />
            </div>
          )}
        </article>
      );

    case "output":
      return (
        <article className={`${cls}${m.final ? " msg-final" : ""}`} data-mid={m.id}>
          <header className="msg-head">
            {m.final ? (
              <span className="who who-final">Final answer</span>
            ) : (
              <span className="who who-output">{m.tool === "commentary" ? "Commentary" : "Output"}</span>
            )}
            {showModel && <ModelBadge model={m.model} provider={m.provider} />}
            {m.inherited && <span className="tag">inherited</span>}
            <Actions m={m} />
          </header>
          <div className="msg-body">
            <Markdown id={`${m.id}:${t.isFull}`} text={t.text} />
            <Truncation m={m} t={t} />
          </div>
        </article>
      );

    case "tool_call":
    case "tool_result":
    case "context": {
      const isResult = m.kind === "tool_result";
      const label = m.kind === "context" ? "Context" : (m.tool ?? (isResult ? "result" : "tool"));
      return (
        <article className={`${cls} row-msg`} data-mid={m.id}>
          <button className="row-head" onClick={ui.toggle} aria-expanded={ui.expanded}>
            <span className="row-icon">{isResult ? <IconReturn size={12} /> : m.kind === "context" ? "§" : <IconTool size={12} />}</span>
            <span className="row-tool">{label}</span>
            <span className="row-preview">{(m.kind === "tool_call" ? toolPreview(t.text) : firstLine(t.text, 200)) || <em>empty</em>}</span>
            <span className="row-time">{fmtTime(m.ts)}</span>
          </button>
          {ui.expanded && (
            <div className="row-body">
              <CodeBlock text={t.text} />
              <div className="row-foot">
                {showModel && <ModelBadge model={m.model} provider={m.provider} />}
                <Truncation m={m} t={t} />
                <Actions m={m} />
              </div>
            </div>
          )}
        </article>
      );
    }

    case "event":
    default: {
      const multi = t.text.trim().includes("\n");
      return (
        <article className={`${cls} msg-event`} data-mid={m.id}>
          <button className="event-line" onClick={multi ? ui.toggle : undefined} aria-expanded={multi ? ui.expanded : undefined} disabled={!multi}>
            <span className="event-rule" />
            <span className="event-text">{firstLine(t.text, 180)}</span>
            {multi && <IconChevron size={10} className={`chev ${ui.expanded ? "open" : ""}`} />}
            <span className="event-time">{fmtTime(m.ts)}</span>
            <span className="event-rule" />
          </button>
          {multi && ui.expanded && (
            <div className="event-body">
              <Markdown id={`${m.id}:${t.isFull}`} text={t.text} />
              <Truncation m={m} t={t} />
            </div>
          )}
        </article>
      );
    }
  }
});
