"use client";

import { Suspense, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import { announce } from "@/lib/announcer";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { ApiError, api } from "@/api/client";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { RolePortrait, roleProfile } from "@/components/domain/RolePortrait";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { LoadingBlock } from "@/components/ui/LoadingBlock";
import { Select } from "@/components/ui/Field";
import { LinkButton } from "@/components/ui/LinkButton";
import { formatRelative } from "@/utils/time";
import type { ScenarioSummary } from "@/types/models";

const ALL_ROLES = "all";
const ALL_DIMENSIONS = "all";

/** 输入方式文案：文字 / 语音二值来自契约 modalitySupport。 */
function modalityText(item: ScenarioSummary): string {
  if (item.modalitySupport.text && item.modalitySupport.voice) return "文字 / 语音";
  if (item.modalitySupport.text) return "文字";
  return "语音";
}

function formBadgeLabel(stableKey: string): string | null {
  const key = stableKey.toLowerCase();
  if (key === "i01" || key === "c01") return "等值卷 A";
  if (key === "i02" || key === "p01") return "等值卷 B";
  return null;
}

function ScenarioCard({ scenario, single }: { scenario: ScenarioSummary; single: boolean }): React.JSX.Element {
  const who = roleProfile(scenario.scenarioStableKey);
  const form = formBadgeLabel(scenario.scenarioStableKey);
  return (
    <Card className={`flex h-full min-w-0 flex-col ${single ? "sm:p-7" : ""}`}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <RolePortrait person={who.key} />
          <div>
            <p className="text-body font-semibold text-ink">{scenario.roleName || who.label}</p>
            <p className="text-help text-ink-soft">约 {scenario.estimatedMinutes} 分钟 · {modalityText(scenario)}</p>
          </div>
        </div>
        <span className="cs-numeric text-help font-semibold uppercase text-ink-soft">{scenario.scenarioStableKey}</span>
      </div>
      <h2 className="mt-5 text-h3 font-semibold text-ink">{scenario.scenarioTitle}</h2>
      <p className="mt-2 max-w-prose flex-1 text-body text-ink-soft">{scenario.goal}</p>
      {single && scenario.summary && scenario.summary !== scenario.goal ? (
        <p className="mt-2 max-w-prose text-body text-ink-soft">{scenario.summary}</p>
      ) : null}
      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
        <div className="flex flex-wrap items-center gap-2">
          {form ? <Badge variant="info">{form}</Badge> : null}
          <span className="text-micro text-ink-soft">{formatRelative(scenario.publishedAt)}发布</span>
        </div>
        <LinkButton
          href={`/scenario?id=${encodeURIComponent(scenario.scenarioStableKey)}`}
          aria-label={`查看任务 · ${scenario.scenarioTitle}`}
          variant="primary"
        >
          查看任务
        </LinkButton>
      </div>
    </Card>
  );
}

/** 错误态文案：服务端 message 在前、可执行的下一步在后（契约错误体 → 人话）。 */
function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    return `${error.message}${errorGuidance(error.code)}`;
  }
  return "请重试；若持续失败，请保留页面信息联系平台管理员。";
}

function CatalogFallback(): React.JSX.Element {
  return (
    <AppShell
      header={
        <PageHeader
          title="任务库"
          subtitle="选一个想练的情境，先看看对话角色和开场白。"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "任务库" }]}
        />
      }
    >
      <div className="mx-auto max-w-content">
        <LoadingBlock cards={3} />
      </div>
    </AppShell>
  );
}

export default function CatalogPage(): React.JSX.Element {
  return (
    <Suspense fallback={<CatalogFallback />}>
      <CatalogContent />
    </Suspense>
  );
}

function CatalogContent(): React.JSX.Element {
  const params = useSearchParams();
  const dimensionParam = params.get("dimension") ?? ALL_DIMENSIONS;
  const [role, setRole] = useState(ALL_ROLES);
  const [dimensionOverride, setDimensionOverride] = useState<{
    fromParam: string;
    value: string;
  } | null>(null);
  const dimension =
    dimensionOverride && dimensionOverride.fromParam === dimensionParam
      ? dimensionOverride.value
      : dimensionParam || ALL_DIMENSIONS;

  const { data, loading, error, reload } = useAsyncResource(async () => {
    const first = await api.scenarios();
    if (!first.nextCursor) return first;
    const allItems = [...first.items];
    let cursor: string | null | undefined = first.nextCursor;
    const seen = new Set<string>();
    while (cursor && !seen.has(cursor)) {
      seen.add(cursor);
      const page = await api.scenarios({ cursor });
      allItems.push(...page.items);
      cursor = page.nextCursor;
    }
    return { ...first, items: allItems, nextCursor: null };
  }, []);

  const published = useMemo(() => data?.items ?? [], [data]);

  // 角色筛选项从目录数据派生，不写死角色名：内容维护者新增角色时筛选自动跟上，
  // 也不会出现「筛选项里有目录中不存在的角色」这种对不上账的选项。
  const roleOptions = useMemo(() => {
    const names = Array.from(new Set(published.map((item) => item.roleName)));
    return [
      { value: ALL_ROLES, label: "全部角色" },
      ...names.map((name) => ({ value: name, label: name })),
    ];
  }, [published]);

  const dimensionOptions = useMemo(() => {
    const codes = Array.from(
      new Set(published.flatMap((item) => item.dimensionCodes ?? [])),
    ).sort();
    if (dimension !== ALL_DIMENSIONS && !codes.includes(dimension)) {
      codes.push(dimension);
      codes.sort();
    }
    return [
      { value: ALL_DIMENSIONS, label: "全部维度" },
      ...codes.map((code) => ({ value: code, label: code })),
    ];
  }, [published, dimension]);

  const items = useMemo(
    () =>
      published.filter((item) => {
        if (role !== ALL_ROLES && item.roleName !== role) return false;
        if (dimension !== ALL_DIMENSIONS && !(item.dimensionCodes ?? []).includes(dimension)) {
          return false;
        }
        return true;
      }),
    [published, role, dimension],
  );

  return (
    <AppShell
      header={
        <PageHeader
          title="任务库"
          subtitle="选一个想练的情境，先看看对话角色和开场白。"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "任务库" }]}
          actions={
            <div className="w-48">
              <Select
                label="按角色筛选"
                value={role}
                onChange={(event) => {
                  const next = event.target.value;
                  setRole(next);
                  announce(
                    next === ALL_ROLES
                      ? "已显示全部角色的任务"
                      : `已筛选角色：${roleOptions.find((option) => option.value === next)?.label ?? next}`,
                  );
                }}
                options={roleOptions}
              />
            </div>
          }
        />
      }
    >
      <div className="mx-auto max-w-content">
        {loading ? (
          <LoadingBlock cards={3} />
        ) : error ? (
          /* 错误态（design.md §5.5）：danger Alert + 重试；服务端 message 与可执行提示都给 */
          <ErrorAlert title="任务目录加载失败" onRetry={reload}>
            {errorText(error)}
          </ErrorAlert>
        ) : published.length === 0 ? (
          /* 目录本身为空：与「筛选无结果」分开，否则空页上的「看全部任务」是死路 */
          <EmptyState
            title="目前没有已发布任务"
            description="新任务发布后会出现在这里。你也可以先查看以前的练习记录。"
            action={
              <div className="flex flex-wrap items-center justify-center gap-3">
                <Button variant="secondary" onClick={reload}>
                  重新加载
                </Button>
                <LinkButton href="/progress" variant="ghost">
                  去成长页
                </LinkButton>
              </div>
            }
          />
        ) : items.length === 0 ? (
          <EmptyState
            title="没有符合条件的任务"
            description="试试其他角色或能力维度，或清除筛选条件。"
            action={
              <Button
                variant="secondary"
                onClick={() => {
                  setRole(ALL_ROLES);
                  setDimensionOverride({ fromParam: dimensionParam, value: ALL_DIMENSIONS });
                }}
              >
                看全部任务
              </Button>
            }
          />
        ) : (
          <>
            <div className="mb-5 flex flex-wrap items-end justify-between gap-4">
              <p className="text-help text-ink-soft" aria-live="polite">
                共 {items.length} 个已发布任务
                {role !== ALL_ROLES ? `（角色：${role}）` : ""}
                {dimension !== ALL_DIMENSIONS ? `（维度：${dimension}）` : ""}
                {dimension !== ALL_DIMENSIONS && items.length === published.length && (
                  <span className="mt-1 block">全部任务都覆盖 {dimension}，可再按角色缩小范围。</span>
                )}
              </p>
              <div className="w-44">
                <Select
                  label="按维度筛选"
                  value={dimension}
                  onChange={(event) => {
                    const next = event.target.value;
                    setDimensionOverride({ fromParam: dimensionParam, value: next });
                    announce(
                      next === ALL_DIMENSIONS
                        ? "已显示全部维度的任务"
                        : `已筛选维度：${next}`,
                    );
                  }}
                  options={dimensionOptions}
                />
              </div>
            </div>
            <ul
              className="grid list-none gap-6 p-0"
              style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 300px), 1fr))" }}
            >
              {items.map((scenario) => (
                <li key={scenario.scenarioStableKey} className="min-w-0">
                  <ScenarioCard scenario={scenario} single={items.length === 1} />
                </li>
              ))}
            </ul>
            <p className="mt-6 text-help text-ink-soft">
              参加前后测时，请按要求选择等值卷 A（I01 与 C01）或等值卷 B（I02 与 P01）。日常练习可自由选择。
            </p>
          </>
        )}
      </div>
    </AppShell>
  );
}
