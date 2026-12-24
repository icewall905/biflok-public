// DataTable: a column table with row actions, an empty state and optional CSV export.
import type { ReactNode } from "react";
import { EmptyState } from "./status";

export type Column<T> = {
  key: string;
  header: ReactNode;
  align?: "start" | "end";
  render?: (row: T) => ReactNode;
  text?: (row: T) => string | number | null | undefined;
};

function cellText(value: unknown): string {
  if (value == null) return "";
  if (Array.isArray(value)) return value.join(", ");
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function csvValue(value: string): string {
  return /[",\n]/.test(value) ? `"${value.replaceAll('"', '""')}"` : value;
}

export function toCsv<T>(columns: readonly Column<T>[], rows: readonly T[]): string {
  const line = (values: string[]) => values.map(csvValue).join(",");
  return [line(columns.map(column => column.key)),
    ...rows.map(row => line(columns.map(column =>
      cellText(column.text ? column.text(row) : (row as Record<string, unknown>)[column.key]))))].join("\n") + "\n";
}

export function downloadCsv(name: string, contents: string): void {
  const file = new Blob([contents], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = name.endsWith(".csv") ? name : `${name}.csv`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function DataTable<T>({ columns, rows, rowKey, actions, onRowClick, empty = "Nothing here yet.",
  loading = false, csv, className }: {
  columns: readonly Column<T>[];
  rows: readonly T[];
  /** A row's React key; `undefined` uses its position (only for a list that is replaced wholesale). */
  rowKey: (row: T) => string | number | undefined;
  actions?: (row: T) => ReactNode;
  /** A whole row opens its detail: the row is a link for the keyboard, the pointer and screen readers. */
  onRowClick?: (row: T) => void;
  empty?: ReactNode;
  loading?: boolean;
  csv?: { name: string; columns?: readonly Column<T>[] };
  className?: string;
}) {
  const showActions = Boolean(actions);
  return <div className="data-table">
    {csv && rows.length > 0 && <div className="table-tools">
      <button type="button" className="secondary" onClick={() => downloadCsv(csv.name, toCsv(csv.columns ?? columns, rows))}>
        Download CSV
      </button>
    </div>}
    {loading && !rows.length
      ? <p className="helper" role="status">Loading…</p>
      : !rows.length
        ? <EmptyState title={empty} />
        : <div className={`table-wrap ${className ?? ""}`}>
          <table>
            <thead><tr>
              {columns.map(column => <th key={column.key} scope="col"
                className={column.align === "end" ? "align-end" : undefined}>{column.header}</th>)}
              {showActions && <th scope="col" className="align-end"><span className="visually-hidden">Actions</span></th>}
            </tr></thead>
            <tbody>{rows.map((row, index) => <tr key={rowKey(row) ?? index}
              className={onRowClick ? "row-link" : undefined}
              onClick={onRowClick ? event => {
                // A link or button in the row keeps its own action.
                if ((event.target as HTMLElement).closest("a, button")) return;
                onRowClick(row);
              } : undefined}
              tabIndex={onRowClick ? 0 : undefined}
              onKeyDown={onRowClick ? event => {
                if (event.target !== event.currentTarget) return;
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  onRowClick(row);
                }
              } : undefined}>
              {columns.map(column => <td key={column.key} className={column.align === "end" ? "align-end" : undefined}>
                {column.render ? column.render(row)
                  : cellText((row as Record<string, unknown>)[column.key]) || "—"}
              </td>)}
              {showActions && <td className="align-end row-actions">{actions?.(row)}</td>}
            </tr>)}</tbody>
          </table>
        </div>}
  </div>;
}
