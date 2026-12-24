// The sign of a bee's trade: one stroke icon per kind of job, on a 24x24 grid. Decoration beside
// the job in words, so it is always hidden from assistive technology.
import type { JobIcon as Name } from "../lib/hive-stage";

const PATHS: Record<Name, string> = {
  search: "M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM15.5 15.5 21 21",
  eye: "M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  mail: "M3 5h18v14H3zM3 6l9 7 9-7",
  calendar: "M4 5h16v16H4zM4 10h16M8 2.5V7M16 2.5V7",
  food: "M7 3v18M4 3v5a3 3 0 0 0 6 0V3M17 21v-7M17 14c-3 0-3-11 0-11v11z",
  film: "M3 5h18v14H3zM10 9l5 3-5 3z",
  server: "M4 4h16v7H4zM4 13h16v7H4zM8 7.5h.01M8 16.5h.01",
  house: "M3 11 12 3l9 8M5.5 9.5V21h13V9.5M10 21v-6h4v6",
  book: "M5 3h14v18H7a2 2 0 0 1-2-2zM5 19a2 2 0 0 1 2-2h12M9 7h6",
  talk: "M4 4h16v12h-9l-5 4.5V16H4zM8 10h.01M12 10h.01M16 10h.01",
  screen: "M3 4h18v12H3zM8 21h8M12 16v5",
  heart: "M12 20S3 14.5 3 8.7A4.7 4.7 0 0 1 12 7a4.7 4.7 0 0 1 9 1.7C21 14.5 12 20 12 20z",
  news: "M4 4h13v16H6a2 2 0 0 1-2-2zM17 9h3v9a2 2 0 0 1-2 2M7.5 8h6M7.5 12h6M7.5 16h4",
  hive: "M12 2.5 20 7v10l-8 4.5L4 17V7zM12 9l3 1.7v3.6L12 16l-3-1.7v-3.6z",
  tool: "M14.5 6.5a4.5 4.5 0 0 1 6-1.5L17 8.5l1.5 1.5L22 6.5a4.5 4.5 0 0 1-6.5 5.5L7 20.5 3.5 17 12 8.5a4.5 4.5 0 0 1 2.5-2z",
  check: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM8 12.5l3 3 5.5-6.5",
};

export function JobIcon({ name, size = 20 }: { name: Name; size?: number }) {
  return <svg className="job-icon" viewBox="0 0 24 24" width={size} height={size} aria-hidden="true" focusable="false">
    <path d={PATHS[name]} />
  </svg>;
}
