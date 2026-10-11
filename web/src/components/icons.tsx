import type { SVGProps } from "react";

type P = SVGProps<SVGSVGElement> & { size?: number };

function Svg({ size = 16, children, ...rest }: P) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.4}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...rest}
    >
      {children}
    </svg>
  );
}

export const IconChevron = (p: P) => (
  <Svg {...p}>
    <path d="M6 4l4 4-4 4" />
  </Svg>
);
export const IconSearch = (p: P) => (
  <Svg {...p}>
    <circle cx="7" cy="7" r="4.5" />
    <path d="M10.5 10.5L14 14" />
  </Svg>
);
export const IconLink = (p: P) => (
  <Svg {...p}>
    <path d="M6.5 9.5l3-3" />
    <path d="M7 4.5l1-1a2.8 2.8 0 014 4l-1 1" />
    <path d="M9 11.5l-1 1a2.8 2.8 0 01-4-4l1-1" />
  </Svg>
);
export const IconCopy = (p: P) => (
  <Svg {...p}>
    <rect x="5.5" y="5.5" width="8" height="8" rx="1.5" />
    <path d="M10.5 5.5V3.5a1 1 0 00-1-1h-6a1 1 0 00-1 1v6a1 1 0 001 1h2" />
  </Svg>
);
export const IconClose = (p: P) => (
  <Svg {...p}>
    <path d="M4 4l8 8M12 4l-8 8" />
  </Svg>
);
export const IconPlus = (p: P) => (
  <Svg {...p}>
    <path d="M8 3v10M3 8h10" />
  </Svg>
);
export const IconMinus = (p: P) => (
  <Svg {...p}>
    <path d="M3 8h10" />
  </Svg>
);
export const IconFit = (p: P) => (
  <Svg {...p}>
    <path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10" />
  </Svg>
);
export const IconExternal = (p: P) => (
  <Svg {...p}>
    <path d="M9 2.5h4.5V7M13.5 2.5L7.5 8.5" />
    <path d="M12 9.5v3a1 1 0 01-1 1H3.5a1 1 0 01-1-1V5a1 1 0 011-1h3" />
  </Svg>
);
export const IconBranch = (p: P) => (
  <Svg {...p}>
    <circle cx="4.5" cy="3.5" r="1.5" />
    <circle cx="4.5" cy="12.5" r="1.5" />
    <circle cx="11.5" cy="5.5" r="1.5" />
    <path d="M4.5 5v6M11.5 7c0 2.5-3 2.5-6.2 4.3" />
  </Svg>
);
export const IconFolder = (p: P) => (
  <Svg {...p}>
    <path d="M2 4.5a1 1 0 011-1h3l1.5 1.5H13a1 1 0 011 1V12a1 1 0 01-1 1H3a1 1 0 01-1-1z" />
  </Svg>
);
export const IconSubagent = (p: P) => (
  <Svg {...p}>
    <path d="M3 2.5v6a2 2 0 002 2h7" />
    <path d="M10 8.5l2 2-2 2" />
  </Svg>
);
export const IconMirror = (p: P) => (
  <Svg {...p}>
    <rect x="2" y="3" width="5" height="10" rx="1" />
    <rect x="9" y="3" width="5" height="10" rx="1" strokeDasharray="1.6 1.6" />
  </Svg>
);
export const IconTool = (p: P) => (
  <Svg {...p}>
    <path d="M9.8 2.7a3.2 3.2 0 00-3.9 4.1L2.6 10.1a1.2 1.2 0 001.7 1.7l3.3-3.3a3.2 3.2 0 004.1-3.9L9.8 6.5 8.4 5.1z" />
  </Svg>
);
export const IconReturn = (p: P) => (
  <Svg {...p}>
    <path d="M13 3.5v4a2 2 0 01-2 2H3.5" />
    <path d="M6 7l-2.5 2.5L6 12" />
  </Svg>
);
export const IconSpark = (p: P) => (
  <Svg {...p}>
    <path d="M8 2v3M8 11v3M2 8h3M11 8h3M4 4l2 2M10 10l2 2M12 4l-2 2M6 10l-2 2" />
  </Svg>
);

/** Simple geometric glyphs per source (not vendor logos). */
export function SourceIcon({ source, size = 14 }: { source: string | null | undefined; size?: number }) {
  const s = source ?? "";
  let body;
  if (s.startsWith("claude")) {
    body = <path d="M8 2.5v11M3.2 5.2l9.6 5.6M3.2 10.8l9.6-5.6" />;
  } else if (s === "codex") {
    body = <path d="M8 2l5.2 3v6L8 14l-5.2-3V5z" />;
  } else if (s.startsWith("t3")) {
    body = (
      <>
        <path d="M2.5 3.5h11" />
        <path d="M8 3.5V13" />
        <path d="M5 13h6" />
      </>
    );
  } else if (s === "cursor") {
    body = <path d="M3.5 2.5l9 5-4 1.2-1.6 4.3z" />;
  } else if (s.startsWith("grok")) {
    body = (
      <>
        <circle cx="8" cy="8" r="5.3" />
        <path d="M4.5 12.5l7-9" />
      </>
    );
  } else if (s === "aria") {
    body = <path d="M2 8h1.5M4.8 5.5v5M7.4 3v10M10 5v6M12.6 7v2M14 8h0" />;
  } else {
    body = <circle cx="8" cy="8" r="4.5" />;
  }
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className="source-icon"
    >
      {body}
    </svg>
  );
}
