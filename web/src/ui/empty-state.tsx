// MascotEmptyState: a role mascot above a required text label, with an optional caption and action.
import type { ReactNode } from "react";

/** Visible label when a caller forgets `label`: the mascot never replaces the text. */
const FALLBACK_LABEL = "Nothing to show yet.";
/** The image is labelled, never decorative: alt="" would hide it from screen readers. */
const FALLBACK_ALT = "Biflok mascot";
/** Art is sized by CSS; the attributes only reserve the box before it loads. */
const ART_SIZE = 96;

let warnedEmptyLabel = false;

function warnEmptyLabel() {
  if (warnedEmptyLabel) return;
  warnedEmptyLabel = true;
  console.warn("MascotEmptyState: `label` must be a non-empty string. Pass the visible text label; the mascot never replaces it.");
}

/**
 * Empty state built around a role mascot and the text that explains it.
 *
 * `label` is required and always rendered as visible text, so the mascot only ever
 * illustrates the message. `alt` describes the illustration and is never empty: when
 * it is omitted it is derived from `role`, then from a generic mascot name. An empty
 * `label` is a programming error, so the component warns once in the console and shows
 * a visible fallback label. `role` is the role name, shown as a caption.
 *
 * The caller imports the role SVG; import only the roles you use:
 *
 * ```tsx
 * import scout from "../assets/mascots/scout.svg";
 * import { Button, MascotEmptyState } from "../ui";
 *
 * <MascotEmptyState mascotSrc={scout} label="No suggestions to review" role="scout"
 *   description="New suggestions land here once a conversation has been processed."
 *   action={<Button variant="secondary">Refresh</Button>} />
 * ```
 */
export function MascotEmptyState({ mascotSrc, label, alt, role, description, action, className }: {
  mascotSrc: string;
  label: string;
  alt?: string;
  role?: string;
  description?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  const visibleLabel = typeof label === "string" ? label.trim() : "";
  if (!visibleLabel) warnEmptyLabel();
  const roleName = typeof role === "string" ? role.trim() : "";
  const altText = (typeof alt === "string" ? alt.trim() : "") ||
    (roleName ? `Mascot for the ${roleName} role` : FALLBACK_ALT);
  const classes = className ? `empty-state empty-state-mascot ${className}` : "empty-state empty-state-mascot";
  return <figure className={classes}>
    <img src={mascotSrc} alt={altText} width={ART_SIZE} height={ART_SIZE} />
    <figcaption>
      {roleName && <p className="empty-state-role">{roleName}</p>}
      <p><strong>{visibleLabel || FALLBACK_LABEL}</strong></p>
      {description && <p className="empty-state-description">{description}</p>}
      {action && <div className="button-line">{action}</div>}
    </figcaption>
  </figure>;
}
