import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface Column<T> {
  key: string;
  header: ReactNode;
  /** 数值列：右对齐 + 等宽 + tabular-nums，便于逐行比对（design.md §4.7）。 */
  numeric?: boolean;
  render: (row: T, index: number) => ReactNode;
}

export interface TableProps<T> {
  caption?: ReactNode;
  columns: Array<Column<T>>;
  rows: T[];
  rowKey: (row: T, index: number) => string;
  empty?: ReactNode;
  className?: string;
}

/**
 * 表格（design.md §4.7）：容器 surface / radius-lg / overflow hidden；
 * 表头 sunken 高 40px，数据行高 44px；空表内嵌空态而不是空白。
 */
export function Table<T>({
  caption,
  columns,
  rows,
  rowKey,
  empty,
  className,
}: TableProps<T>): React.JSX.Element {
  return (
    <div className={cn("overflow-hidden rounded-lg border border-line bg-surface", className)}>
      <table className="w-full border-collapse text-left">
        {caption ? (
          <caption className="caption-bottom px-4 py-3 text-left text-help text-ink-soft">
            {caption}
          </caption>
        ) : null}
        <thead>
          <tr className="h-10 border-b border-line bg-sunken">
            {columns.map((column) => (
              <th
                key={column.key}
                scope="col"
                className={cn(
                  "px-4 text-help font-medium text-ink-soft",
                  column.numeric && "text-right",
                )}
              >
                {column.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && empty ? (
            <tr>
              <td colSpan={columns.length} className="p-6">
                {empty}
              </td>
            </tr>
          ) : (
            rows.map((row, index) => (
              <tr
                key={rowKey(row, index)}
                className="h-11 border-b border-line text-body text-ink last:border-0"
              >
                {columns.map((column) => (
                  <td
                    key={column.key}
                    className={cn(
                      "px-4 align-middle",
                      column.numeric && "cs-numeric text-ink",
                    )}
                  >
                    {column.render(row, index)}
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
