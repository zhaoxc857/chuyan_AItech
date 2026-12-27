"use client";

import { Table, type Column } from "@/components/ui/Table";
import type { DimensionResult } from "@/types/models";

export interface DimensionTableProps {
  dimensions: DimensionResult[];
  /** 表格标题（caption）；雷达图等价表必须含「等价数据」。 */
  caption?: string;
  className?: string;
}

export function dimensionScoreText(row: DimensionResult): string {
  if (row.score !== null) return row.score.toFixed(1);
  if (row.notObservedReason === "rater_disagreement") return "评分分歧，未计分";
  return row.observedCriteria > 0 ? "仅单项等级" : "未观察到";
}

/**
 * 维度表（design.md §4.7 / §0.2-2）：等宽 + tabular-nums，数值列右对齐，
 * 便于逐行比对 25.0 / 75.0 / 100.0。
 * 未计分与真实的零分分开。表格与雷达图使用相同的原因说明。
 */
export function DimensionTable({
  dimensions,
  caption = "维度等价数据表：维度 × 维度分（0–100，一位小数）",
  className,
}: DimensionTableProps): React.JSX.Element {
  const columns: Array<Column<DimensionResult>> = [
    { key: "dimension", header: "维度", render: (row) => row.name },
    {
      key: "score",
      header: "本次",
      numeric: true,
      render: dimensionScoreText,
    },
    {
      key: "weight",
      header: "权重",
      numeric: true,
      render: (row) => row.weight.toFixed(2),
    },
    {
      key: "observed",
      header: "已观察指标",
      numeric: true,
      render: (row) => `${row.observedCriteria}/${row.criteria.length}`,
    },
  ];

  return (
    <Table
      className={className}
      caption={caption}
      rows={dimensions}
      rowKey={(row) => row.code}
      columns={columns}
    />
  );
}
