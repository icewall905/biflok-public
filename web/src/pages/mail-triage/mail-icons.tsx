// Inline monochrome SVG icons for the Mail workspace. No dependency, no external asset:
// every icon inherits `currentColor`, is hidden from screen readers and sized by CSS.
import type { ReactNode } from "react";

function Icon({ children, className }: { children: ReactNode; className?: string }) {
  return <svg className={className ? `mail-icon ${className}` : "mail-icon"} viewBox="0 0 24 24"
    aria-hidden="true" focusable="false">{children}</svg>;
}

export function IconInbox() {
  return <Icon><path d="M3 13h5l1.5 3h5L16 13h5" /><path d="M5 5h14l2 8v6H3v-6l2-8z" /></Icon>;
}

export function IconSent() {
  return <Icon><path d="M22 2 11 13" /><path d="M22 2 15 22l-4-9-9-4z" /></Icon>;
}

export function IconDrafts() {
  return <Icon><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><path d="M14 2v6h6" /></Icon>;
}

export function IconTrash() {
  return <Icon><path d="M3 6h18" /><path d="M8 6V4h8v2" /><path d="M19 6l-1 14H6L5 6" /><path d="M10 11v6M14 11v6" /></Icon>;
}

export function IconJunk() {
  return <Icon><path d="M12 3 2 21h20L12 3z" /><path d="M12 9v5" /><path d="M12 17.5h.01" /></Icon>;
}

export function IconArchive() {
  return <Icon><rect x="3" y="3" width="18" height="5" rx="1" /><path d="M5 8v13h14V8" /><path d="M10 12h4" /></Icon>;
}

export function IconFolder() {
  return <Icon><path d="M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /></Icon>;
}

/** The folder's monochrome role icon: inbox, sent, drafts, trash, junk, archive, else a plain folder. */
export function FolderIcon({ special }: { special?: string | null }) {
  switch ((special ?? "").toLowerCase()) {
    case "inbox": return <IconInbox />;
    case "sent": return <IconSent />;
    case "drafts": return <IconDrafts />;
    case "trash": return <IconTrash />;
    case "junk": return <IconJunk />;
    case "archive": return <IconArchive />;
    default: return <IconFolder />;
  }
}

export function IconSearch() {
  return <Icon><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></Icon>;
}

export function IconCompose() {
  return <Icon><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z" /></Icon>;
}

export function IconReply() {
  return <Icon><path d="M9 17 4 12l5-5" /><path d="M20 18v-2a4 4 0 0 0-4-4H4" /></Icon>;
}

export function IconReplyAll() {
  return <Icon><path d="m7 17-5-5 5-5" /><path d="m13 17-5-5 5-5" /><path d="M20 18v-2a4 4 0 0 0-4-4H8" /></Icon>;
}

export function IconForward() {
  return <Icon><path d="m15 17 5-5-5-5" /><path d="M4 18v-2a4 4 0 0 1 4-4h12" /></Icon>;
}

export function IconSparkle() {
  return <Icon><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z" /><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z" /></Icon>;
}

export function IconMail() {
  return <Icon><rect x="3" y="5" width="18" height="14" rx="2" /><path d="m3 7 9 6 9-6" /></Icon>;
}

export function IconMailOpen() {
  return <Icon><path d="M3 9V7a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v2" /><path d="m3 9 9 6 9-6" /><path d="M3 9v8a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V9" /></Icon>;
}

export function IconPaperclip() {
  return <Icon><path d="m21 11-9 9a5 5 0 0 1-7-7l9-9a3.5 3.5 0 0 1 5 5l-9 9a2 2 0 0 1-3-3l8-8" /></Icon>;
}

export function IconFile() {
  return <Icon><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><path d="M14 2v6h6" /></Icon>;
}

export function IconDownload() {
  return <Icon><path d="M12 3v12" /><path d="m7 10 5 5 5-5" /><path d="M5 21h14" /></Icon>;
}

export function IconClose() {
  return <Icon><path d="m6 6 12 12M18 6 6 18" /></Icon>;
}

export function IconClock() {
  return <Icon><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></Icon>;
}

export function IconMove() {
  return <Icon><path d="M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /><path d="M10 13h6" /><path d="m13.5 10.5 2.5 2.5-2.5 2.5" /></Icon>;
}

export function IconRefresh() {
  return <Icon><path d="M21 12a9 9 0 1 1-2.64-6.36" /><path d="M21 3v6h-6" /></Icon>;
}

export function IconBack() {
  return <Icon><path d="m15 18-6-6 6-6" /></Icon>;
}

export function IconChevronDown() {
  return <Icon><path d="m6 9 6 6 6-6" /></Icon>;
}

/** Pop out: a window with an arrow leaving its corner. */
export function IconPopOut() {
  return <Icon><path d="M14 4h6v6" /><path d="m20 4-8 8" /><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" /></Icon>;
}

/** Install as an app: a tray with an arrow into it. */
export function IconInstall() {
  return <Icon><path d="M12 3v11" /><path d="m7.5 9.5 4.5 4.5 4.5-4.5" /><rect x="3" y="15" width="18" height="6" rx="1.5" /></Icon>;
}
