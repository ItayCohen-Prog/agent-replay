import { Marked } from "marked";
import DOMPurify from "dompurify";

const marked = new Marked({ gfm: true, breaks: true, async: false });

// Links open in a new tab; transcripts are untrusted text.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});

const cache = new Map<string, string>();
const MAX_CACHE = 600;
/** Above this size markdown parsing gets slow; such texts render as plain pre blocks. */
export const MARKDOWN_LIMIT = 120_000;

export function renderMarkdown(key: string, text: string): string {
  const hit = cache.get(key);
  if (hit !== undefined) return hit;
  const raw = marked.parse(text) as string;
  const html = DOMPurify.sanitize(raw, { USE_PROFILES: { html: true } });
  if (cache.size > MAX_CACHE) {
    const first = cache.keys().next().value;
    if (first !== undefined) cache.delete(first);
  }
  cache.set(key, html);
  return html;
}

type Hljs = typeof import("highlight.js/lib/common").default;
let hljsPromise: Promise<Hljs> | null = null;

function loadHljs(): Promise<Hljs> {
  hljsPromise ??= import("highlight.js/lib/common").then((m) => m.default);
  return hljsPromise;
}

/** Highlights code blocks inside `root` (loads highlight.js on first use). */
export function highlightWithin(root: HTMLElement | null) {
  if (!root) return;
  const blocks = root.querySelectorAll<HTMLElement>("pre code:not([data-hl])");
  if (!blocks.length) return;
  loadHljs().then((hljs) => {
    blocks.forEach((el) => {
      if (el.dataset.hl) return;
      el.dataset.hl = "1";
      if ((el.textContent?.length ?? 0) > 60_000) return;
      const lang = [...el.classList].find((c) => c.startsWith("language-"))?.slice(9);
      try {
        if (lang && hljs.getLanguage(lang)) {
          el.innerHTML = hljs.highlight(el.textContent ?? "", { language: lang, ignoreIllegals: true }).value;
        } else {
          el.innerHTML = hljs.highlightAuto(el.textContent ?? "").value;
        }
        el.classList.add("hljs");
      } catch {
        /* leave unhighlighted */
      }
    });
  });
}

/** Highlights a single plain string (for tool blocks). Returns escaped HTML. */
export async function highlightText(text: string, lang?: string): Promise<string> {
  const hljs = await loadHljs();
  if (lang && hljs.getLanguage(lang)) return hljs.highlight(text, { language: lang, ignoreIllegals: true }).value;
  return hljs.highlightAuto(text, ["json", "bash", "python", "typescript", "diff", "yaml", "xml"]).value;
}
