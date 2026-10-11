import type { Kind } from "../api";

export const KIND_LABELS: Record<Kind, string> = {
  user: "User",
  agent: "Agent ↔ agent",
  thinking: "Thinking",
  output: "Output",
  tool_call: "Tool call",
  tool_result: "Tool result",
  context: "Injected context",
  event: "Event",
};

export const KIND_SHORT: Record<Kind, string> = {
  user: "User",
  agent: "Agent",
  thinking: "Thinking",
  output: "Output",
  tool_call: "Tool calls",
  tool_result: "Tool results",
  context: "Context",
  event: "Events",
};

export const SOURCE_LABELS: Record<string, string> = {
  "claude-code": "Claude Code",
  codex: "Codex",
  t3: "T3 Code",
  "t3-code": "T3 Code",
  cursor: "Cursor",
  grok: "Grok Bot",
  "grok-bot": "Grok Bot",
  aria: "Aria voice",
  hermes: "Hermes Agent",
  gemini: "Gemini CLI",
  "grok-cli": "Grok CLI",
  vscode: "VS Code Copilot",
  opencode: "OpenCode",
  "claude-desktop": "Claude desktop",
};

export const PROVIDER_LABELS: Record<string, string> = {
  anthropic: "Anthropic",
  openai: "OpenAI",
  xai: "xAI",
  google: "Google",
  cursor: "Cursor",
  moonshot: "Moonshot",
  zhipu: "Zhipu",
  meta: "Meta",
  deepseek: "DeepSeek",
  alibaba: "Alibaba",
  mistral: "Mistral",
};

export const sourceLabel = (s: string | null | undefined) => (s ? (SOURCE_LABELS[s] ?? s) : "Unknown");
export const providerLabel = (p: string | null | undefined) => (p ? (PROVIDER_LABELS[p] ?? p) : "Unknown");

const dateFmt = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "short", day: "numeric" });
const dateTimeFmt = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});
const timeFmt = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });

export function fmtDate(ts: number | null | undefined): string {
  return ts ? dateFmt.format(new Date(ts * 1000)) : "—";
}
export function fmtDateTime(ts: number | null | undefined): string {
  return ts ? dateTimeFmt.format(new Date(ts * 1000)) : "—";
}
export function fmtTime(ts: number | null | undefined): string {
  return ts ? timeFmt.format(new Date(ts * 1000)) : "";
}

export function fmtAgo(ts: number | null | undefined): string {
  if (!ts) return "never";
  const s = Date.now() / 1000 - ts;
  if (s < 5) return "just now";
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  if (s < 86400 * 30) return `${Math.round(s / 86400)}d ago`;
  return fmtDate(ts);
}

export function fmtNum(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toLocaleString();
}

export function fmtCompact(n: number | null | undefined): string {
  if (n == null) return "—";
  if (n < 1000) return String(n);
  if (n < 1e6) return `${(n / 1000).toFixed(n < 10000 ? 1 : 0)}k`;
  return `${(n / 1e6).toFixed(1)}M`;
}

export function fmtBytes(n: number | null | undefined): string {
  if (n == null) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v < 10 && i > 0 ? 1 : 0)} ${u[i]}`;
}

export function basename(p: string | null | undefined): string {
  if (!p) return "";
  const parts = p.replace(/\/+$/, "").split("/");
  return parts[parts.length - 1] || p;
}

export function firstLine(text: string, max = 160): string {
  const t = text.trimStart();
  const nl = t.indexOf("\n");
  const line = nl >= 0 ? t.slice(0, nl) : t;
  return line.length > max ? `${line.slice(0, max)}…` : line;
}

export function titleOf(s: { title?: string | null; id: string }): string {
  return s.title?.trim() || "Untitled session";
}

export function relationLabel(r: string | null | undefined): string {
  switch (r) {
    case "subagent":
      return "sub-agent";
    case "delegated":
      return "delegated task";
    case "fork":
      return "fork";
    case "reviewer":
      return "reviewer";
    default:
      return r ?? "";
  }
}
