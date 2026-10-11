import type { CSSProperties } from "react";
import { css, modelColor, providerColor, sourceColor } from "../lib/colors";
import { providerLabel, sourceLabel } from "../lib/format";
import { SourceIcon } from "./icons";

export function ModelBadge({ model, provider, title }: { model: string | null; provider?: string | null; title?: string }) {
  if (!model) return null;
  const c = provider ? providerColor(provider) : modelColor(model);
  return (
    <span
      className="badge badge-model"
      style={{ "--badge": css(c) } as CSSProperties}
      title={title ?? `${model}${provider ? ` · ${providerLabel(provider)}` : ""}`}
    >
      <i className="badge-dot" />
      {model}
    </span>
  );
}

export function ProviderBadge({ provider }: { provider: string | null }) {
  if (!provider) return null;
  return (
    <span className="badge badge-provider" style={{ "--badge": css(providerColor(provider)) } as CSSProperties}>
      <i className="badge-dot" />
      {providerLabel(provider)}
    </span>
  );
}

export function SourceBadge({ source, harness }: { source: string; harness?: string | null }) {
  return (
    <span
      className="badge badge-source"
      style={{ "--badge": css(sourceColor(source)) } as CSSProperties}
      title={harness ?? sourceLabel(source)}
    >
      <SourceIcon source={source} size={12} />
      {harness || sourceLabel(source)}
    </span>
  );
}
