// Status lines and empty states.
import type { ReactNode } from "react";

export type StatusTone = "ok" | "error" | "warn" | "info";

const toneClass: Record<StatusTone, string> = {
  ok: "ok", error: "error", warn: "warn", info: "info",
};

export function StatusMessage({ tone = "info", children, className }: {
  tone?: StatusTone;
  children: ReactNode;
  className?: string;
}) {
  const role = tone === "error" || tone === "warn" ? "alert" : "status";
  return <p className={className ? `status-message ${toneClass[tone]} ${className}` : `status-message ${toneClass[tone]}`}
    role={role}>{children}</p>;
}

export function EmptyState({ title, children, actions }: {
  title: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
}) {
  return <div className="empty-state">
    <p><strong>{title}</strong></p>
    {children && <p className="helper">{children}</p>}
    {actions && <div className="button-line">{actions}</div>}
  </div>;
}
