// Page: the heading and actions every routed page opens with.
import type { ReactNode } from "react";

export function Page({ title, blurb, actions, children, className }: {
  title: ReactNode;
  blurb?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
  className?: string;
}) {
  return <article className={className ? `page ${className}` : "page"}>
    <header className="page-title">
      <div>
        <h1>{title}</h1>
        {blurb && <p>{blurb}</p>}
      </div>
      {actions && <div className="button-line page-actions">{actions}</div>}
    </header>
    {children}
  </article>;
}

export function Section({ title, children, className }: {
  title?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return <section className={className ? `page-section ${className}` : "page-section"}>
    {title && <h2>{title}</h2>}
    {children}
  </section>;
}
