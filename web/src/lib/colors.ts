// Colour system shared by the map (RGB arrays) and the DOM (CSS strings).

export type RGB = [number, number, number];

/** OKLCH (L 0..1, C, H degrees) to sRGB 0..255. */
export function oklch(l: number, c: number, h: number): RGB {
  const hr = (h * Math.PI) / 180;
  const a = c * Math.cos(hr);
  const b = c * Math.sin(hr);
  const l_ = l + 0.3963377774 * a + 0.2158037573 * b;
  const m_ = l - 0.1055613458 * a - 0.0638541728 * b;
  const s_ = l - 0.0894841775 * a - 1.291485548 * b;
  const L = l_ ** 3;
  const M = m_ ** 3;
  const S = s_ ** 3;
  const r = 4.0767416621 * L - 3.3077115913 * M + 0.2309699292 * S;
  const g = -1.2684380046 * L + 2.6097574011 * M - 0.3413193965 * S;
  const bl = -0.0041960863 * L - 0.7034186147 * M + 1.707614701 * S;
  const gamma = (x: number) => {
    const v = x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055;
    return Math.round(Math.min(1, Math.max(0, v)) * 255);
  };
  return [gamma(r), gamma(g), gamma(bl)];
}

export const css = (c: RGB, a = 1) => (a >= 1 ? `rgb(${c[0]} ${c[1]} ${c[2]})` : `rgb(${c[0]} ${c[1]} ${c[2]} / ${a})`);

/**
 * Luminous categorical palette for topics: hues spread by the golden angle so neighbouring
 * indices stay distinct, with lightness alternating slightly to separate similar hues.
 */
export function topicColor(i: number): RGB {
  const h = (35 + i * 137.508) % 360;
  const l = i % 2 === 0 ? 0.8 : 0.72;
  return oklch(l, 0.135, h);
}

function hashStr(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

export const PROVIDER_COLORS: Record<string, RGB> = {
  anthropic: [232, 156, 112],
  openai: [110, 214, 170],
  xai: [214, 218, 228],
  google: [124, 166, 255],
  cursor: [186, 160, 255],
  moonshot: [255, 214, 120],
  zhipu: [120, 210, 230],
  meta: [110, 150, 250],
  deepseek: [90, 140, 255],
  alibaba: [255, 150, 90],
  mistral: [255, 130, 70],
};

export const UNKNOWN: RGB = [120, 124, 142];

export function providerColor(p: string | null | undefined): RGB {
  if (!p) return UNKNOWN;
  return PROVIDER_COLORS[p] ?? oklch(0.78, 0.12, hashStr(p) % 360);
}

export const SOURCE_COLORS: Record<string, RGB> = {
  "claude-code": [232, 156, 112],
  codex: [110, 214, 170],
  t3: [168, 184, 255],
  "t3-code": [168, 184, 255],
  cursor: [186, 160, 255],
  grok: [214, 218, 228],
  "grok-bot": [214, 218, 228],
  aria: [255, 196, 120],
};

export function sourceColor(s: string | null | undefined): RGB {
  if (!s) return UNKNOWN;
  return SOURCE_COLORS[s] ?? oklch(0.78, 0.12, hashStr(s) % 360);
}

/** Models: hue family from provider, shifted per model so siblings differ. */
export function modelColor(model: string | null | undefined, provider?: string | null): RGB {
  if (!model) return UNKNOWN;
  const base = provider ? PROVIDER_COLORS[provider] : undefined;
  const h = hashStr(model);
  if (!base) return oklch(0.78, 0.13, h % 360);
  const baseHue = rgbHue(base);
  const shift = ((h % 7) - 3) * 9;
  const l = 0.7 + ((h >> 3) % 4) * 0.045;
  return oklch(l, 0.12, (baseHue + shift + 360) % 360);
}

function rgbHue([r, g, b]: RGB): number {
  // Approximate OKLCH hue via HSL hue (good enough for a family offset).
  const rr = r / 255,
    gg = g / 255,
    bb = b / 255;
  const max = Math.max(rr, gg, bb),
    min = Math.min(rr, gg, bb);
  if (max === min) return 0;
  const d = max - min;
  let h = 0;
  if (max === rr) h = ((gg - bb) / d) % 6;
  else if (max === gg) h = (bb - rr) / d + 2;
  else h = (rr - gg) / d + 4;
  // HSL hue -> rough OKLCH hue offset
  return (h * 60 + 360 + 25) % 360;
}

/** Recency ramp: old = cold dim indigo, recent = bright warm white-gold. */
export function recencyColor(t: number): RGB {
  const x = Math.min(1, Math.max(0, t));
  const l = 0.42 + 0.45 * x;
  const c = 0.06 + 0.08 * x;
  const h = 275 - 200 * x;
  return oklch(l, c, h);
}

export const KIND_COLORS: Record<string, string> = {
  user: "var(--k-user)",
  agent: "var(--k-agent)",
  thinking: "var(--k-thinking)",
  output: "var(--k-output)",
  tool_call: "var(--k-tool)",
  tool_result: "var(--k-tool)",
  context: "var(--k-context)",
  event: "var(--k-event)",
};
