// Card: the one panel shape every page uses, with its Applies-to badge and actions.
import type { ReactNode } from "react";

export type AppliesTo = "Whole household" | "You" | "This person";

export function Card({ title, description, appliesTo, actions, children, className, as: As = "section" }: {
  title?: ReactNode;
  description?: ReactNode;
  appliesTo?: AppliesTo;
  actions?: ReactNode;
  children?: ReactNode;
  className?: string;
  as?: "section" | "div" | "article";
}) {
  const classes = className ? `card ${className}` : "card";
  return <As className={classes}>
    {(title || description || appliesTo || actions) && <header className="panel-title">
      <div>
        {title && <h2>{title}</h2>}
        {description && <p>{description}</p>}
      </div>
      {(appliesTo || actions) && <div className="card-actions">
        {appliesTo && <Badge>{appliesTo}</Badge>}
        {actions}
      </div>}
    </header>}
    {children}
  </As>;
}

export function Badge({ children, tone = "muted", title }: {
  children: ReactNode;
  tone?: "muted" | "ok" | "warn" | "bad" | "info" | "accent";
  title?: string;
}) {
  return <span className={`badge ${tone}`} title={title}>{children}</span>;
}
