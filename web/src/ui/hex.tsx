// Honeycomb primitives (W2-61): small hex motifs built from theme tokens only.
//
// - HexLoader: three cells that fill in turn; a static row under prefers-reduced-motion.
// - HexDot: a status dot shaped as a hexagon; always paired with a text label by the caller.
// - HexDivider: a thin gold rule with a cell in the middle, for section breaks.
// - HexProgress: a row of cells filled to a fraction, with the number in words for screen readers.
// Card corners use the `.comb-corner` class (CSS only).
import type { ReactNode } from "react";

export function HexLoader({ label = "Loading" }: { label?: string }) {
  return <span className="hex-loader" role="status">
    <span aria-hidden="true"><i /><i /><i /></span>
    <span className="visually-hidden">{label}</span>
  </span>;
}

export function HexDot({ tone = "muted", children }: { tone?: "ok" | "bad" | "warn" | "info" | "accent" | "muted"; children?: ReactNode }) {
  return <span className="hex-dot-line"><span className={`hex-dot hex-dot-${tone}`} aria-hidden="true" />{children}</span>;
}

export function HexDivider() {
  return <div className="hex-divider" role="separator"><span aria-hidden="true" /></div>;
}

export function HexProgress({ value, max, label }: { value: number; max: number; label: string }) {
  const cells = Math.max(1, Math.min(10, max));
  const filled = max > 0 ? Math.round((Math.max(0, Math.min(value, max)) / max) * cells) : 0;
  return <span className="hex-progress" role="img" aria-label={`${label}: ${value} of ${max}`}>
    {Array.from({ length: cells }, (_, index) => <i key={index} className={index < filled ? "on" : undefined} />)}
  </span>;
}
