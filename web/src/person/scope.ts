// One set of person panels serves a person's own pages and an administrator looking at one
// person. The scope decides which endpoints they call; nothing else about them changes.
import type { PageProps } from "../lib/api";
import type { AppliesTo } from "../ui";

export type PersonScope = { kind: "me" } | { kind: "person"; key: string };

export type PersonPanelProps = PageProps & {
  scope: PersonScope;
  /** Whether the caller is an administrator. Defaults by scope: People is an admin page. */
  admin?: boolean;
};

/** `/me` for your own pages, `/people/{key}` for one person. */
export function personPath(scope: PersonScope, suffix = ""): string {
  return scope.kind === "me" ? `/me${suffix}` : `/people/${encodeURIComponent(scope.key)}${suffix}`;
}

/** Scheduled help and phone or speaker channels are an administrator's to change, and the
    server refuses them for everybody else; without this the panels show them as read-only. */
export function isAdmin(scope: PersonScope, admin?: boolean): boolean {
  return admin ?? scope.kind === "person";
}

export function appliesTo(scope: PersonScope): AppliesTo {
  return scope.kind === "me" ? "You" : "This person";
}